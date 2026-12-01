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

import qrcode
from PIL import Image

# PyInstaller's windowed executable has no standard streams.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QRadioButton, QScrollArea, QSizePolicy,
    QStackedWidget, QVBoxLayout, QWidget,
)

from .app_log import is_logging_enabled, log_file_path, log_info, set_logging_enabled
from .core import (
    CONTROLLER, normalize_config, normalize_delivery_target, read_config, write_config,
)
from .engine.adb_client import AdbClient
from .engine.job_filters import daily_to_monthly_k, monthly_k_to_daily
from .engine.ui_probe import component_status, install_probe, uninstall_probe
from .theme import (
    ACCENT, ACCENT_SOFT, APP_QSS, BG, BORDER, DANGER, MUTED, NEUTRAL_BG,
    SUCCESS, SUCCESS_SOFT, SUCCESS_TEXT, SURFACE, TEXT, WHITE,
    FlowLayout, FocusAwarePlainTextEdit, SegmentedControl, StatusBadge,
    make_button, make_card, make_divider, set_button_variant,
)

DAILY_GOAL = 150
NAV_TABS = ("投递任务", "设置")
EXPECTATIONS_PLACEHOLDER = "例如：Python 后端开发，接受实习，不要销售和外包"
PROBE_ACTIONS = {
    'probe_install': ("安装组件", "正在安装手机组件…", "已安装手机组件", install_probe),
    'probe_uninstall': ("卸载组件", "正在卸载手机组件…", "所选手机已卸载组件", uninstall_probe),
}


def _set_invalid(widget: QLineEdit, invalid: bool):
    widget.setProperty("invalid", "true" if invalid else "false")
    widget.style().unpolish(widget)
    widget.style().polish(widget)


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


class _RingCanvas(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(26, 26)
        self._ratio: float | None = 0.0
        self._color = QColor(ACCENT)

    def set_progress(self, ratio: float | None, color: str):
        self._ratio = ratio
        self._color = QColor(color)
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(3.5, 3.5, 19.0, 19.0)
        track_pen = QPen(QColor("#D7E2F5"), 3.0)
        track_pen.setCapStyle(Qt.RoundCap)
        painter.setPen(track_pen)
        painter.drawEllipse(rect)
        if self._ratio is not None and self._ratio > 0:
            fg_pen = QPen(self._color, 3.0)
            fg_pen.setCapStyle(Qt.RoundCap)
            painter.setPen(fg_pen)
            if self._ratio >= 1.0:
                painter.drawEllipse(rect)
            else:
                # Qt angles: 1/16th degree, 90*16 is 12 o'clock, negative is clockwise.
                painter.drawArc(rect, 90 * 16, int(-360 * 16 * self._ratio))


class ProgressRing(QFrame):
    """Compact circular progress ring for daily delivery count (full at DAILY_GOAL)."""

    def __init__(self, parent=None, goal=DAILY_GOAL):
        super().__init__(parent)
        self.goal = goal
        self._count = -1
        self.setStyleSheet(
            "QFrame { background-color: #F2F6FF; border-radius: 10px; }"
        )
        self.setFixedHeight(36)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 5, 12, 5)
        layout.setSpacing(6)
        self.ring = _RingCanvas(self)
        layout.addWidget(self.ring)
        self.label = QLabel("今日投递 0 / 150", self)
        self.label.setStyleSheet(f"color: {TEXT}; font-size: 13px; font-weight: 700; background: transparent;")
        layout.addWidget(self.label)
        self.set_count(0)

    def set_count(self, count):
        if count == self._count:
            return
        self._count = count
        if count is None:
            self.ring.set_progress(None, MUTED)
            self.label.setText("今日投递 不可用")
            self.label.setStyleSheet(f"color: {MUTED}; font-size: 13px; font-weight: 700; background: transparent;")
            return
        ratio = max(0.0, min(1.0, count / self.goal))
        color = SUCCESS if count >= self.goal else ACCENT
        self.ring.set_progress(ratio, color)
        text_color = color if count > 0 else TEXT
        self.label.setText(f"今日投递 {count} / {self.goal}")
        self.label.setStyleSheet(f"color: {text_color}; font-size: 13px; font-weight: 700; background: transparent;")

    def text(self) -> str:
        return self.label.text()


class TagEditor(QWidget):
    def __init__(self, placeholder: str, parse_value=str, on_change=None, parent=None):
        super().__init__(parent)
        self.chips: dict[str, tuple[str, QPushButton]] = {}
        self.parse_value = parse_value
        self.on_change = on_change
        self._active = True

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.entry = QLineEdit()
        self.entry.setPlaceholderText(placeholder)
        self.entry.setFixedHeight(32)
        self.entry.returnPressed.connect(self.add_entry)
        row.addWidget(self.entry, 1)
        self.add_button = make_button("添加", "secondary", height=32, width=54, on_click=self.add_entry)
        row.addWidget(self.add_button)
        root.addLayout(row)

        self.tag_area = QWidget()
        self.tag_layout = FlowLayout(self.tag_area, h_spacing=6, v_spacing=6)
        self.tag_area.hide()
        root.addWidget(self.tag_area)

    def add_entry(self):
        try:
            self.commit_entry()
        except ValueError as err:
            QMessageBox.critical(self.window(), "配置无效", str(err))
            return

    def commit_entry(self):
        value = self.entry.text().strip()
        if value:
            self.add_tag(self.parse_value(value))
        self.entry.clear()

    def add_tag(self, value, *, notify=True):
        key = str(value).casefold()
        if key in self.chips:
            return
        chip = QPushButton(f"{value}  ×", self.tag_area)
        chip.setProperty("variant", "chip")
        chip.setCursor(Qt.PointingHandCursor)
        chip.setEnabled(self._active)
        chip.clicked.connect(lambda _=False, k=key: self._remove_tag(k))
        self.tag_layout.addWidget(chip)
        self.chips[key] = (value, chip)
        self.tag_area.show()
        self.tag_area.updateGeometry()
        if notify and self.on_change is not None:
            self.on_change()

    def _remove_tag(self, key):
        pair = self.chips.pop(key, None)
        if pair is None:
            return
        _, chip = pair
        self.tag_layout.removeWidget(chip)
        chip.deleteLater()
        if not self.chips:
            self.tag_area.hide()
        self.tag_area.updateGeometry()
        if self.on_change is not None:
            self.on_change()

    def clear_tags(self):
        for key in list(self.chips):
            _, chip = self.chips.pop(key)
            self.tag_layout.removeWidget(chip)
            chip.deleteLater()
        self.tag_area.hide()

    def values(self):
        return [value for value, _ in self.chips.values()]

    def set_active(self, active: bool):
        self._active = bool(active)
        self.entry.setEnabled(self._active)
        self.add_button.setEnabled(self._active)
        for _, chip in self.chips.values():
            chip.setEnabled(self._active)


class KeywordFilter(QWidget):
    def __init__(self, label: str, on_change=None, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.checkbox = QCheckBox(label)
        if on_change is not None:
            self.checkbox.toggled.connect(lambda _v: on_change())
        layout.addWidget(self.checkbox)
        self.tags = TagEditor("输入关键词", on_change=on_change)
        layout.addWidget(self.tags)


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
        self._layout.setSpacing(6)

        self.add_toggle = QPushButton("+")
        self.add_toggle.setCursor(Qt.PointingHandCursor)
        self.add_toggle.setFixedSize(26, 26)
        self.add_toggle.setStyleSheet(
            f"QPushButton {{ background-color: {NEUTRAL_BG}; color: {MUTED}; border-radius: 13px;"
            "font-size: 15px; font-weight: 700; padding: 0; }}"
            "QPushButton:hover { background-color: #E2E8F0; }"
        )
        self.add_toggle.clicked.connect(self._open_add)

        self.add_box = QWidget()
        box_layout = QHBoxLayout(self.add_box)
        box_layout.setContentsMargins(0, 0, 0, 0)
        box_layout.setSpacing(4)
        self.add_entry = QLineEdit()
        self.add_entry.setPlaceholderText("序号")
        self.add_entry.setFixedSize(56, 26)
        self.add_entry.returnPressed.connect(self._commit_add)
        self.add_entry.installEventFilter(self)
        box_layout.addWidget(self.add_entry)
        self.add_ok = make_button("✓", "primary", height=26, width=26, on_click=self._commit_add)
        self.add_ok.setStyleSheet("padding: 0; border-radius: 13px;")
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
            chip = QPushButton(str(val))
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
        self.add_toggle.hide()
        self.add_box.show()
        self.add_entry.clear()
        self.add_entry.setFocus()

    def _close_add(self):
        self._adding = False
        self.add_box.hide()
        self.add_toggle.show()

    def _commit_add(self):
        raw = self.add_entry.text().strip()
        if not raw:
            self._close_add()
            return
        try:
            added = _parse_photo_indices(raw)
        except ValueError as err:
            QMessageBox.critical(self.window(), "配置无效", str(err))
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
        layout.setSpacing(4)
        for i in range(digits):
            box = QLineEdit()
            box.setFixedSize(32, 34)
            box.setAlignment(Qt.AlignCenter)
            font = box.font()
            font.setPointSize(11)
            font.setBold(True)
            box.setFont(font)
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
    def __init__(self, cfg=None):
        super().__init__()
        self.cfg = read_config() if cfg is None else normalize_config(cfg)
        self.setWindowTitle("BossApply")
        self._apply_initial_geometry()

        self.events: queue.Queue = queue.Queue()
        self.device_choices: dict[str, tuple[str, int]] = {}
        self.device_source = None
        self.device_operation = None
        self.device_cancel = None
        self.closing = False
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
        self._last_resume_btn_text = None
        self._last_bar_value = None
        self._last_progress_label = None
        self.setup_panel = None
        self._setup_ready_key = None
        self._ollama_connected: bool | None = None
        self._installed_models: list[str] | None = None
        self._wifi_open = True
        self._invalid_entries: set[QLineEdit] = set()
        self.active_tab = NAV_TABS[0]

        # Hidden analysis fields synced when SetupPanel is not yet instantiated
        self._analysis_values = {
            key: str(self.cfg['analysis'][key])
            for key in ('base_url', 'model', 'check_limit', 'timeout', 'num_ctx', 'num_predict')
        }
        self._ai_think_value = {False: '关闭', True: '开启', None: '模型默认'}[self.cfg['analysis']['think']]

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
        self._bind_shortcuts()

        state = CONTROLLER.snapshot()
        self._update_controls(state)
        self._update_today_success(state['today_success'])

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll)
        self._poll_timer.start(250)

    def _apply_initial_geometry(self):
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            width = max(520, min(860, int(avail.width() * 0.92)))
            height = max(460, min(770, int(avail.height() * 0.88)))
            self.setMinimumSize(min(700, width), min(580, height))
            self.resize(width, height)
            x = avail.x() + max(0, (avail.width() - width) // 2)
            y = avail.y() + max(0, (avail.height() - height) // 2)
            self.move(x, y)
        else:
            self.setMinimumSize(700, 580)
            self.resize(860, 770)

    def _bind_shortcuts(self):
        for seq in ("Ctrl+Return", "Ctrl+Enter"):
            sc = QShortcut(QKeySequence(seq), self)
            sc.activated.connect(self.start)
        esc = QShortcut(QKeySequence("Escape"), self)
        esc.activated.connect(self._on_escape)

    def _on_escape(self):
        if CONTROLLER.snapshot()['running']:
            self.stop()

    def _init_ui(self):
        root_widget = QWidget()
        self.setCentralWidget(root_widget)
        root_layout = QVBoxLayout(root_widget)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # --- Top Navigation Bar ---
        topbar = QFrame()
        topbar.setObjectName("TopBar")
        topbar.setFixedHeight(56)
        top_layout = QHBoxLayout(topbar)
        top_layout.setContentsMargins(22, 0, 22, 0)
        top_layout.setSpacing(12)

        brand = QLabel("BossApply")
        brand.setProperty("role", "brand")
        top_layout.addWidget(brand)
        top_layout.addSpacing(12)

        self._nav_buttons: dict[str, QPushButton] = {}
        self._nav_underlines: dict[str, QFrame] = {}
        for tab_name in NAV_TABS:
            tab_box = QWidget()
            tb_layout = QVBoxLayout(tab_box)
            tb_layout.setContentsMargins(0, 10, 0, 0)
            tb_layout.setSpacing(6)
            btn = QPushButton(tab_name)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFixedHeight(34)
            btn.setMinimumWidth(76)
            btn.clicked.connect(lambda _=False, name=tab_name: self._switch_tab(name))
            tb_layout.addWidget(btn)
            underline = QFrame()
            underline.setFixedHeight(2)
            tb_layout.addWidget(underline)
            top_layout.addWidget(tab_box)
            self._nav_buttons[tab_name] = btn
            self._nav_underlines[tab_name] = underline

        top_layout.addStretch(1)
        self.today_success = ProgressRing(topbar, goal=DAILY_GOAL)
        top_layout.addWidget(self.today_success)
        root_layout.addWidget(topbar)

        # --- Stacked 2-Page Host (instant zero-repack switching) ---
        self.stack = QStackedWidget()
        root_layout.addWidget(self.stack, 1)

        self.delivery_scroll = self._make_scroll_page()
        self.settings_scroll = self._make_scroll_page()
        self._page_indices = {
            NAV_TABS[0]: self.stack.addWidget(self.delivery_scroll),
            NAV_TABS[1]: self.stack.addWidget(self.settings_scroll),
        }

        self._build_delivery_page(self.delivery_scroll.widget().layout())
        self._build_settings_page(self.settings_scroll.widget().layout())
        self._update_nav_styles()

    @staticmethod
    def _make_scroll_page() -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(22, 14, 22, 16)
        layout.setSpacing(12)
        scroll.setWidget(inner)
        return scroll

    def _update_nav_styles(self):
        for name, btn in self._nav_buttons.items():
            active = name == self.active_tab
            color = ACCENT if active else MUTED
            weight = "700" if active else "500"
            btn.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {color}; font-size: 14px;"
                f"font-weight: {weight}; border-radius: 8px; padding: 4px 12px; }}"
                f"QPushButton:hover {{ background: {SURFACE}; }}"
            )
            self._nav_underlines[name].setStyleSheet(
                f"background-color: {ACCENT if active else 'transparent'}; border-radius: 1px;"
            )

    def _build_delivery_page(self, content: QVBoxLayout):
        # --- Card 1: 手机设备 ---
        dev_card = make_card()
        dev_layout = QHBoxLayout(dev_card)
        dev_layout.setContentsMargins(18, 12, 18, 12)
        dev_layout.setSpacing(10)
        dev_title = QLabel("手机设备")
        dev_title.setProperty("role", "title")
        dev_layout.addWidget(dev_title)
        self.device_menu = QComboBox()
        self.device_menu.setFixedHeight(34)
        self.device_menu.addItem("请先检测或连接手机")
        self.device_menu.activated.connect(lambda _i: self._check_device_component())
        dev_layout.addWidget(self.device_menu, 1)
        self.scan_btn = make_button("检测设备", "secondary", height=34, width=96, on_click=self.detect)
        dev_layout.addWidget(self.scan_btn)
        content.addWidget(dev_card)

        # --- Card 2: 筛选条件（单行薪资区间 + 排除关键词） ---
        filter_card = make_card()
        fc_layout = QVBoxLayout(filter_card)
        fc_layout.setContentsMargins(18, 14, 18, 14)
        fc_layout.setSpacing(10)

        fc_title = QLabel("筛选条件")
        fc_title.setProperty("role", "title")
        fc_layout.addWidget(fc_title)

        salary_row = QHBoxLayout()
        salary_row.setSpacing(8)
        sal_lbl = QLabel("薪资")
        sal_lbl.setProperty("role", "field")
        salary_row.addWidget(sal_lbl)
        self.salary_min = QLineEdit()
        self.salary_min.setPlaceholderText("最低")
        self.salary_min.setFixedSize(72, 32)
        self.salary_min.textChanged.connect(lambda _t: self._schedule_autosave())
        self.salary_min.returnPressed.connect(self._blur_and_save)
        salary_row.addWidget(self.salary_min)
        dash = QLabel("—")
        dash.setProperty("role", "muted")
        salary_row.addWidget(dash)
        self.salary_max = QLineEdit()
        self.salary_max.setPlaceholderText("最高")
        self.salary_max.setFixedSize(72, 32)
        self.salary_max.textChanged.connect(lambda _t: self._schedule_autosave())
        self.salary_max.returnPressed.connect(self._blur_and_save)
        salary_row.addWidget(self.salary_max)

        self.salary_unit_menu = SegmentedControl(["K/月", "元/天"], "K/月", height=32)
        self.salary_unit_menu.changed.connect(self._on_salary_unit_changed)
        salary_row.addWidget(self.salary_unit_menu)
        salary_row.addSpacing(8)

        self.allow_negotiable_salary = QCheckBox("允许面议")
        self.allow_negotiable_salary.toggled.connect(lambda _v: self._schedule_autosave())
        salary_row.addWidget(self.allow_negotiable_salary)
        salary_row.addStretch(1)
        fc_layout.addLayout(salary_row)

        fc_layout.addWidget(make_divider())

        self.keyword_filters: dict[str, KeywordFilter] = {}
        exclude_grid = QGridLayout()
        exclude_grid.setHorizontalSpacing(14)
        exclude_grid.setColumnStretch(0, 1)
        exclude_grid.setColumnStretch(1, 1)
        for col, (kind, label) in enumerate((("exclude", "排除 · 岗位名称"), ("require_exclude", "排除 · 岗位要求"))):
            editor = KeywordFilter(label, on_change=self._schedule_autosave)
            exclude_grid.addWidget(editor, 0, col, Qt.AlignTop)
            self.keyword_filters[kind] = editor
        fc_layout.addLayout(exclude_grid)
        content.addWidget(filter_card)

        # --- Card 3: 投递模式 ---
        mode_card = make_card()
        mc_layout = QVBoxLayout(mode_card)
        mc_layout.setContentsMargins(18, 14, 18, 14)
        mc_layout.setSpacing(10)

        mode_top = QHBoxLayout()
        mode_top.setSpacing(10)
        self.mode_menu = SegmentedControl(["普通投递", "AI 投递"], "普通投递", height=34)
        self.mode_menu.changed.connect(self._mode_changed)
        mode_top.addWidget(self.mode_menu)
        mode_top.addStretch(1)

        lim_lbl = QLabel("目标份数")
        lim_lbl.setProperty("role", "field")
        mode_top.addWidget(lim_lbl)
        self.limit = QLineEdit()
        self.limit.setFixedSize(64, 32)
        self.limit.textChanged.connect(lambda _t: self._schedule_autosave())
        self.limit.editingFinished.connect(self._commit_target)
        self.limit.returnPressed.connect(self._blur_and_save)
        mode_top.addWidget(self.limit)
        lim_suf = QLabel("份")
        lim_suf.setProperty("role", "field")
        mode_top.addWidget(lim_suf)
        mc_layout.addLayout(mode_top)

        # Ordinary mode: include keywords
        self.ordinary_panel = QWidget()
        inc_grid = QGridLayout(self.ordinary_panel)
        inc_grid.setContentsMargins(0, 0, 0, 0)
        inc_grid.setHorizontalSpacing(14)
        inc_grid.setColumnStretch(0, 1)
        inc_grid.setColumnStretch(1, 1)
        for col, (kind, label) in enumerate((("include", "包含 · 岗位名称"), ("require_include", "包含 · 岗位要求"))):
            editor = KeywordFilter(label, on_change=self._schedule_autosave)
            inc_grid.addWidget(editor, 0, col, Qt.AlignTop)
            self.keyword_filters[kind] = editor
        mc_layout.addWidget(self.ordinary_panel)

        # AI mode: 3-state model status bar + expectations + threshold + checkboxes
        self.ai_fields = QWidget()
        ai_layout = QVBoxLayout(self.ai_fields)
        ai_layout.setContentsMargins(0, 0, 0, 0)
        ai_layout.setSpacing(10)

        self.model_bar = QPushButton("未检测到模型")
        self.model_bar.setCursor(Qt.PointingHandCursor)
        self.model_bar.setFixedHeight(34)
        self.model_bar.clicked.connect(self.open_ai_setup)
        ai_layout.addWidget(self.model_bar)

        exp_lbl = QLabel("岗位预期")
        exp_lbl.setStyleSheet(f"color: {TEXT}; font-size: 13px; font-weight: 700;")
        ai_layout.addWidget(exp_lbl)

        self.expectations_box = FocusAwarePlainTextEdit(require_focus_for_wheel=True, enter_commits=True)
        self.expectations_box.setPlaceholderText(EXPECTATIONS_PLACEHOLDER)
        self.expectations_box.setFixedHeight(108)
        self.expectations_box.textChanged.connect(self._schedule_autosave)
        self.expectations_box.committed.connect(self._flush_autosave)
        self.expectations_box.ctrl_enter_pressed.connect(self.start)
        ai_layout.addWidget(self.expectations_box)

        ai_bottom = QHBoxLayout()
        ai_bottom.setSpacing(12)
        th_lbl = QLabel("通过分数")
        th_lbl.setProperty("role", "field")
        ai_bottom.addWidget(th_lbl)
        self.ai_threshold = QLineEdit()
        self.ai_threshold.setFixedSize(72, 32)
        self.ai_threshold.textChanged.connect(lambda _t: self._schedule_autosave())
        self.ai_threshold.returnPressed.connect(self._blur_and_save)
        ai_bottom.addWidget(self.ai_threshold)

        self.list_screen_cb = QCheckBox("列表粗筛（不符直接跳过）")
        self.list_screen_cb.toggled.connect(self._on_list_screen_toggle)
        ai_bottom.addWidget(self.list_screen_cb)

        self.fast_apply_cb = QCheckBox("明显对口直接投递")
        self.fast_apply_cb.toggled.connect(lambda _v: self._schedule_autosave())
        ai_bottom.addWidget(self.fast_apply_cb)
        ai_bottom.addStretch(1)
        ai_layout.addLayout(ai_bottom)

        self.ai_fields.hide()
        mc_layout.addWidget(self.ai_fields)
        content.addWidget(mode_card)

        # --- Card 4: 发送方式 ---
        send_card = make_card()
        self.send_card = send_card
        sc_layout = QVBoxLayout(send_card)
        sc_layout.setContentsMargins(18, 11, 18, 11)
        sc_layout.setSpacing(10)

        send_top = QHBoxLayout()
        send_top.setSpacing(12)
        s_title = QLabel("发送方式")
        s_title.setProperty("role", "title")
        send_top.addWidget(s_title)
        s_sub = QLabel("BOSS 默认招呼语")
        s_sub.setProperty("role", "field")
        send_top.addWidget(s_sub)
        send_top.addStretch(1)
        self.image_enabled = QCheckBox("招呼后发送图片")
        self.image_enabled.toggled.connect(self._on_image_toggle)
        send_top.addWidget(self.image_enabled)
        sc_layout.addLayout(send_top)

        self.image_area = QWidget()
        img_row = QHBoxLayout(self.image_area)
        img_row.setContentsMargins(0, 0, 0, 0)
        img_row.setSpacing(10)
        alb_lbl = QLabel("相册")
        alb_lbl.setProperty("role", "field")
        img_row.addWidget(alb_lbl)
        self.album = QLineEdit()
        self.album.setFixedSize(130, 32)
        self.album.textChanged.connect(lambda _t: self._schedule_autosave())
        self.album.returnPressed.connect(self._blur_and_save)
        img_row.addWidget(self.album)
        idx_lbl = QLabel("照片序号")
        idx_lbl.setProperty("role", "field")
        img_row.addWidget(idx_lbl)
        self.photo_indices = CompactIndexChips(on_change=self._schedule_autosave)
        img_row.addWidget(self.photo_indices, 1)
        self.original = QCheckBox("原图发送")
        self.original.toggled.connect(lambda _v: self._schedule_autosave())
        img_row.addWidget(self.original)
        self.image_area.hide()
        sc_layout.addWidget(self.image_area)
        content.addWidget(send_card)

        # --- Actions + Progress + Live Logs ---
        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.start_btn = make_button("开始投递", "primary", height=42, on_click=self.start)
        actions.addWidget(self.start_btn, 1)
        self.resume_btn = make_button("继续投递", "secondary", height=42, on_click=self.resume)
        actions.addWidget(self.resume_btn, 1)
        self.stop_btn = make_button("停止", "neutral", height=42, width=96, on_click=self.stop)
        actions.addWidget(self.stop_btn)
        content.addLayout(actions)

        self.resume_notice = QLabel("")
        self.resume_notice.setProperty("role", "muted")
        self.resume_notice.setWordWrap(True)
        self.resume_notice.hide()
        content.addWidget(self.resume_notice)

        prog_row = QHBoxLayout()
        prog_row.setSpacing(12)
        self.progress_label = QLabel("就绪")
        self.progress_label.setProperty("role", "field")
        prog_row.addWidget(self.progress_label)
        self.status = QLabel("")
        self.status.setProperty("role", "muted")
        prog_row.addWidget(self.status)
        prog_row.addStretch(1)
        self.progress_count = QLabel("本次任务 0 / 0")
        self.progress_count.setProperty("role", "field")
        prog_row.addWidget(self.progress_count)
        content.addLayout(prog_row)

        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        content.addWidget(self.bar)

        self.logs = FocusAwarePlainTextEdit(require_focus_for_wheel=False, enter_commits=False)
        self.logs.setObjectName("LogBox")
        self.logs.setReadOnly(True)
        self.logs.setFixedHeight(112)
        self.logs.ctrl_enter_pressed.connect(self.start)
        content.addWidget(self.logs)
        content.addStretch(1)

    def _build_settings_page(self, content: QVBoxLayout):
        # --- Card 1 host: AI 模型 ---
        self.setup_host = QWidget()
        self.setup_host_layout = QVBoxLayout(self.setup_host)
        self.setup_host_layout.setContentsMargins(0, 0, 0, 0)
        self.setup_host_layout.setSpacing(0)
        content.addWidget(self.setup_host)

        # --- Card 2: WiFi 无线调试（未连设备默认展开，连上设备自动折叠） ---
        wifi_card = make_card()
        wc_layout = QVBoxLayout(wifi_card)
        wc_layout.setContentsMargins(18, 12, 18, 14)
        wc_layout.setSpacing(10)

        wifi_top = QHBoxLayout()
        wifi_top.setSpacing(8)
        wt = QLabel("WiFi 无线调试")
        wt.setProperty("role", "title")
        wifi_top.addWidget(wt)
        self.wifi_status_badge = StatusBadge("未连接", "neutral")
        self.wifi_status_badge.setFixedHeight(24)
        wifi_top.addWidget(self.wifi_status_badge)
        wifi_top.addStretch(1)
        self.wifi_toggle_btn = make_button("收起  ▾", "ghost", height=26, on_click=self._toggle_wifi_panel)
        wifi_top.addWidget(self.wifi_toggle_btn)
        wc_layout.addLayout(wifi_top)

        self.wifi_body = QWidget()
        wb_layout = QHBoxLayout(self.wifi_body)
        wb_layout.setContentsMargins(0, 2, 0, 0)
        wb_layout.setSpacing(16)

        qr_col = QFrame()
        qr_col.setStyleSheet(
            f"QFrame {{ background-color: {BG}; border: 1px solid {BORDER}; border-radius: 10px; }}"
        )
        qr_layout = QVBoxLayout(qr_col)
        qr_layout.setContentsMargins(12, 10, 12, 8)
        qr_layout.setSpacing(4)
        self.qr_image_label = QLabel("")
        self.qr_image_label.setFixedSize(144, 144)
        self.qr_image_label.setAlignment(Qt.AlignCenter)
        self.qr_image_label.setStyleSheet(f"background-color: {WHITE}; border-radius: 6px; border: none;")
        qr_layout.addWidget(self.qr_image_label, 0, Qt.AlignCenter)
        qr_cap = QLabel("扫码配对")
        qr_cap.setProperty("role", "muted")
        qr_cap.setStyleSheet("border: none; background: transparent;")
        qr_cap.setAlignment(Qt.AlignCenter)
        qr_layout.addWidget(qr_cap)
        wb_layout.addWidget(qr_col, 0, Qt.AlignTop)

        manual_col = QVBoxLayout()
        manual_col.setSpacing(12)

        pair_row = QHBoxLayout()
        pair_row.setSpacing(10)
        p_addr_box = QVBoxLayout()
        p_addr_box.setSpacing(4)
        pa_lbl = QLabel("配对地址")
        pa_lbl.setProperty("role", "muted")
        p_addr_box.addWidget(pa_lbl)
        self.pair_address = QLineEdit()
        self.pair_address.setPlaceholderText("192.168.1.5:37215")
        self.pair_address.setFixedSize(168, 34)
        p_addr_box.addWidget(self.pair_address)
        pair_row.addLayout(p_addr_box)

        p_code_box = QVBoxLayout()
        p_code_box.setSpacing(4)
        pc_lbl = QLabel("配对码")
        pc_lbl.setProperty("role", "muted")
        p_code_box.addWidget(pc_lbl)
        self.pair_code = CodePinInput(digits=6)
        self.pair_code.submitted.connect(self.pair_wifi)
        p_code_box.addWidget(self.pair_code)
        pair_row.addLayout(p_code_box)

        self.pair_btn = make_button("配对", "primary", height=34, width=72, on_click=self.pair_wifi)
        pair_row.addWidget(self.pair_btn, 0, Qt.AlignBottom)
        pair_row.addStretch(1)
        manual_col.addLayout(pair_row)

        wifi_row = QHBoxLayout()
        wifi_row.setSpacing(10)
        w_addr_box = QVBoxLayout()
        w_addr_box.setSpacing(4)
        wa_lbl = QLabel("连接地址")
        wa_lbl.setProperty("role", "muted")
        w_addr_box.addWidget(wa_lbl)
        self.wifi_address = QLineEdit()
        self.wifi_address.setPlaceholderText("192.168.1.5:41234")
        self.wifi_address.setFixedSize(240, 34)
        self.wifi_address.returnPressed.connect(self.connect_wifi)
        w_addr_box.addWidget(self.wifi_address)
        wifi_row.addLayout(w_addr_box)
        self.wifi_connect_btn = make_button("连接", "primary", height=34, width=72, on_click=self.connect_wifi)
        wifi_row.addWidget(self.wifi_connect_btn, 0, Qt.AlignBottom)
        wifi_row.addStretch(1)
        manual_col.addLayout(wifi_row)
        manual_col.addStretch(1)
        wb_layout.addLayout(manual_col, 1)

        wc_layout.addWidget(self.wifi_body)
        content.addWidget(wifi_card)

        # --- Card 3: 连接与控制 ---
        conn_card = make_card()
        cc_layout = QVBoxLayout(conn_card)
        cc_layout.setContentsMargins(18, 14, 18, 14)
        cc_layout.setSpacing(10)

        cc_title = QLabel("连接与控制")
        cc_title.setProperty("role", "title")
        cc_layout.addWidget(cc_title)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(10)
        self._reader_group = QButtonGroup(self)
        self.reader_buttons: dict[str, QRadioButton] = {}
        for value, title in (("command", "ADB 命令"), ("component", "手机组件")):
            radio = QRadioButton(title)
            radio.clicked.connect(self._choose_reader_manually)
            self._reader_group.addButton(radio)
            ctrl_row.addWidget(radio)
            self.reader_buttons[value] = radio
        ctrl_row.addSpacing(6)
        self.probe_actions: dict[str, QPushButton] = {}
        for kind, (title, *_) in PROBE_ACTIONS.items():
            btn = make_button(title, "secondary", height=30, width=84,
                              on_click=lambda _=False, a=kind: self._run_probe_action(a))
            ctrl_row.addWidget(btn)
            self.probe_actions[kind] = btn
        self.probe_hint = StatusBadge("未连接", "neutral")
        self.probe_hint.setFixedHeight(24)
        ctrl_row.addWidget(self.probe_hint)
        ctrl_row.addStretch(1)
        cc_layout.addLayout(ctrl_row)

        adb_row = QHBoxLayout()
        adb_row.setSpacing(12)
        port_box = QVBoxLayout()
        port_box.setSpacing(4)
        p_lbl = QLabel("端口")
        p_lbl.setProperty("role", "muted")
        port_box.addWidget(p_lbl)
        self.port = QLineEdit()
        self.port.setPlaceholderText("0 自动")
        self.port.setFixedSize(96, 32)
        self.port.textChanged.connect(lambda _t: self._schedule_autosave())
        self.port.returnPressed.connect(self._blur_and_save)
        port_box.addWidget(self.port)
        adb_row.addLayout(port_box)

        path_box = QVBoxLayout()
        path_box.setSpacing(4)
        pa2_lbl = QLabel("路径")
        pa2_lbl.setProperty("role", "muted")
        path_box.addWidget(pa2_lbl)
        self.adb_path = QLineEdit()
        self.adb_path.setPlaceholderText("auto 自动查找")
        self.adb_path.setFixedHeight(32)
        self.adb_path.textChanged.connect(lambda _t: self._schedule_autosave())
        self.adb_path.returnPressed.connect(self._blur_and_save)
        path_box.addWidget(self.adb_path)
        adb_row.addLayout(path_box, 1)
        cc_layout.addLayout(adb_row)

        log_row = QHBoxLayout()
        log_row.setSpacing(10)
        self.diag_log_enabled = QCheckBox("记录诊断日志")
        self.diag_log_enabled.setChecked(is_logging_enabled())
        self.diag_log_enabled.toggled.connect(self._on_diag_log_toggle)
        log_row.addWidget(self.diag_log_enabled)
        open_log_btn = make_button("打开日志", "neutral", height=26, width=74, on_click=self._open_diag_log)
        log_row.addWidget(open_log_btn)
        log_row.addStretch(1)
        cc_layout.addLayout(log_row)

        content.addWidget(conn_card)
        content.addStretch(1)

    # --- Navigation & SetupPanel ---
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
            for key in self._analysis_values:
                self._analysis_values[key] = str(settings['analysis'][key])
            self._ai_think_value = {False: '关闭', True: '开启', None: '模型默认'}[settings['analysis']['think']]
            self._setup_ready_key = ready_key
            self._model_label()

        self.setup_panel = SetupPanel(
            self.setup_host, cfg, BASE_DIR / 'setup-records',
            CONTROLLER.analysis_runtime, apply,
            on_model_display_change=self._sync_model_label_from_panel,
            on_change=self._schedule_autosave,
            on_service_status=self._on_service_status,
        )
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

    def _switch_tab(self, tab_name: str):
        if tab_name in ("AI 服务与模型", "系统设置"):
            tab_name = "设置"
        if tab_name not in self._page_indices:
            return
        if tab_name != "设置":
            self.cancel_qr_pairing()
        if tab_name == "设置":
            try:
                panel = self._ensure_setup_panel()
                if not (panel.worker and panel.worker.is_alive()):
                    panel.sync_config(self._make_config())
            except (ValueError, RuntimeError) as exc:
                QMessageBox.critical(self, "无法打开设置", str(exc))
                tab_name = NAV_TABS[0]
        self.active_tab = tab_name
        self._update_nav_styles()
        self.stack.setCurrentIndex(self._page_indices[tab_name])
        if tab_name == NAV_TABS[0]:
            self._model_label()
        elif tab_name == "设置":
            if self.setup_panel is not None:
                self.setup_panel.ensure_checked()
            self._maybe_start_qr()

    def open_ai_setup(self):
        if not self._ai_enabled() or self.closing or self.device_operation is not None or CONTROLLER.snapshot()['running']:
            return
        self._switch_tab("设置")

    # --- WiFi & Diagnostic Log ---
    def _set_wifi_expanded(self, expanded: bool):
        self._wifi_open = bool(expanded)
        self.wifi_body.setVisible(self._wifi_open)
        self.wifi_toggle_btn.setText("收起  ▾" if self._wifi_open else "展开  ▸")
        if self._wifi_open:
            self._maybe_start_qr()
        else:
            self.cancel_qr_pairing()

    def _toggle_wifi_panel(self):
        self._set_wifi_expanded(not self._wifi_open)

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
                QMessageBox.critical(self, '无法打开日志', str(exc))
        else:
            QMessageBox.information(self, '诊断日志位置', str(target))

    # --- Salary & Mode Helpers ---
    @staticmethod
    def _format_num(value):
        if value is None:
            return ""
        num = float(value)
        return str(int(num)) if num.is_integer() else f"{num:g}"

    def _on_salary_unit_changed(self, new_unit: str):
        if self._loading:
            return
        convert = monthly_k_to_daily if new_unit == "元/天" else daily_to_monthly_k
        self._loading = True
        try:
            for edit in (self.salary_min, self.salary_max):
                raw = edit.text().strip()
                if raw:
                    try:
                        val = float(raw)
                        if val > 0:
                            edit.setText(self._format_num(convert(val)))
                    except ValueError:
                        pass
        finally:
            self._loading = False
        self._schedule_autosave()

    def _ai_enabled(self) -> bool:
        return self.mode_menu.value() == "AI 投递"

    def _mode_changed(self, value: str):
        self._ai_toggle()
        self._schedule_autosave()

    def _ai_toggle(self):
        enabled = self._ai_enabled()
        for kind in ('include', 'require_include'):
            editor = self.keyword_filters[kind]
            editor.checkbox.setEnabled(not enabled)
            editor.tags.set_active(not enabled)
        self.ordinary_panel.setVisible(not enabled)
        self.ai_fields.setVisible(enabled)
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
        model = self.setup_panel.model_text() if self.setup_panel is not None else self._analysis_values['model'].strip()
        state = CONTROLLER.snapshot()
        running_ai = bool(state.get('running') and state.get('mode') in ('ai_delivery', 'analysis'))
        if not model:
            self.model_bar.setText("未检测到模型")
            self.model_bar.setStyleSheet(
                f"QPushButton {{ background-color: {NEUTRAL_BG}; color: {MUTED}; border-radius: 9px;"
                "text-align: left; padding: 0 12px; font-weight: 700; }}"
                f"QPushButton:hover {{ background-color: #E2E8F0; }}"
            )
            return
        from .setup.gui import display_model_name
        label = display_model_name(model)
        installed_missing = (
            self._installed_models is not None
            and model not in self._installed_models
            and not any(m == f"{model}:latest" for m in self._installed_models)
        )
        if running_ai:
            self.model_bar.setText(f"{label} · 使用中")
            self.model_bar.setStyleSheet(
                f"QPushButton {{ background-color: {SUCCESS_SOFT}; color: {SUCCESS_TEXT}; border-radius: 9px;"
                "text-align: left; padding: 0 12px; font-weight: 700; }}"
            )
        elif self._ollama_connected is False or installed_missing:
            self.model_bar.setText("未检测到模型")
            self.model_bar.setStyleSheet(
                f"QPushButton {{ background-color: {NEUTRAL_BG}; color: {MUTED}; border-radius: 9px;"
                "text-align: left; padding: 0 12px; font-weight: 700; }}"
                f"QPushButton:hover {{ background-color: #E2E8F0; }}"
            )
        else:
            self.model_bar.setText(label)
            self.model_bar.setStyleSheet(
                f"QPushButton {{ background-color: {ACCENT_SOFT}; color: {ACCENT}; border-radius: 9px;"
                "text-align: left; padding: 0 12px; font-weight: 700; }}"
                "QPushButton:hover { background-color: #D9E7FF; }"
            )

    # --- Status & Validation ---
    def _set_status(self, text: str, color: str = MUTED, *, auto_clear: bool | None = None):
        self._status_clear_timer.stop()
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {color}; font-size: 12px;")
        if auto_clear is None:
            auto_clear = bool(text) and (
                text.startswith("✓") or text == "模型设置已保存" or color == SUCCESS_TEXT
            )
        if auto_clear and not self.closing:
            self._status_clear_timer.start(3000)

    def _clear_status(self):
        if not self.closing:
            self.status.setText("")

    def _clear_invalid_borders(self):
        for entry in list(self._invalid_entries):
            _set_invalid(entry, False)
        self._invalid_entries.clear()

    def _mark_invalid_fields(self, err):
        self._clear_invalid_borders()
        msg = str(err)
        targets: list[QLineEdit] = []
        try:
            normalize_delivery_target(self.limit.text())
        except ValueError:
            targets.append(self.limit)
        for edit in (self.salary_min, self.salary_max):
            raw = edit.text().strip()
            if raw:
                try:
                    if float(raw) <= 0:
                        targets.append(edit)
                except ValueError:
                    targets.append(edit)
        if not targets and any(word in msg for word in ('薪资', '日薪', '月薪')):
            targets.extend(e for e in (self.salary_min, self.salary_max) if e.text().strip())
        try:
            val = float(self.ai_threshold.text())
            if not (0 <= val <= 100):
                targets.append(self.ai_threshold)
        except ValueError:
            targets.append(self.ai_threshold)
        if not targets and any(word in msg for word in ('通过分数', '阈值', 'threshold')):
            targets.append(self.ai_threshold)
        if not targets and any(word in msg for word in ('目标', '份数')):
            targets.append(self.limit)
        for edit in targets:
            _set_invalid(edit, True)
            self._invalid_entries.add(edit)

    def _commit_target(self):
        if self._loading:
            return
        try:
            self.limit.setText(str(normalize_delivery_target(self.limit.text())))
        except ValueError:
            pass
        self._schedule_autosave()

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
            self._set_status("✓ 已自动保存", SUCCESS_TEXT)
        except ValueError as err:
            self._mark_invalid_fields(err)
            self._set_status(f"未保存：{err}", DANGER)
        except OSError as err:
            self._set_status(f"未保存：{err}", DANGER)

    # --- Load / Export Config ---
    def _load(self):
        self._loading = True
        try:
            c = self.cfg
            reader = c['device']['ui_reader']
            if reader in self.reader_buttons:
                self.reader_buttons[reader].setChecked(True)
            self.limit.setText(str(c['run']['limit']))
            self.album.setText(str(c['image']['album']))
            self.port.setText(str(c['device']['port']))
            self.adb_path.setText(str(c['device']['path']))

            min_m, max_m = c['filters'].get('min_monthly_salary_k'), c['filters'].get('max_monthly_salary_k')
            min_d, max_d = c['filters'].get('min_daily_salary'), c['filters'].get('max_daily_salary')
            if min_m is not None or max_m is not None:
                self.salary_unit_menu.set_value("K/月")
                self.salary_min.setText(self._format_num(min_m))
                self.salary_max.setText(self._format_num(max_m))
            elif min_d is not None or max_d is not None:
                self.salary_unit_menu.set_value("元/天")
                self.salary_min.setText(self._format_num(min_d))
                self.salary_max.setText(self._format_num(max_d))
            else:
                self.salary_unit_menu.set_value("K/月")
                self.salary_min.clear()
                self.salary_max.clear()
            self.allow_negotiable_salary.setChecked(bool(c['filters']['allow_negotiable_salary']))

            self.image_enabled.setChecked(bool(c['actions']['image']))
            self.original.setChecked(bool(c['image']['original']))
            self.photo_indices.set_values(c['image']['indices'], notify=False)
            self.image_area.setVisible(bool(c['actions']['image']))

            for kind, kf in self.keyword_filters.items():
                kf.checkbox.setChecked(bool(c['filters'][f'{kind}_enabled']))
                kf.tags.clear_tags()
                for keyword in c['filters'][f'{kind}_keywords']:
                    kf.tags.add_tag(keyword, notify=False)

            legacy_analysis = c['ai']['enabled'] and not c['ai']['auto_apply']
            ai_on = bool(c['ai']['enabled'] and not legacy_analysis)
            self.mode_menu.set_value("AI 投递" if ai_on else "普通投递")
            for key in self._analysis_values:
                self._analysis_values[key] = str(c['analysis'][key])
            self._ai_think_value = {False: '关闭', True: '开启', None: '模型默认'}[c['analysis']['think']]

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
        for val, btn in self.reader_buttons.items():
            if btn.isChecked():
                return val
        return 'command'

    def _choose_reader_manually(self):
        self._automatic_reader_device = None
        self._schedule_autosave()

    def _apply_detected_reader(self, mode: str):
        self._automatic_reader_device = self.device_choices.get(self.device_menu.currentText())
        if mode in self.reader_buttons:
            self.reader_buttons[mode].setChecked(True)

    def _device_config(self):
        cfg = copy.deepcopy(self.cfg['device'])
        cfg['path'] = self.adb_path.text().strip() or 'auto'
        cfg['port'] = self.port.text()
        cfg['serial'] = 'auto'
        return normalize_config({'device': cfg})['device']

    @staticmethod
    def _device_source(cfg):
        return cfg['path'], cfg['port']

    def _selected_device(self, cfg):
        if self.device_source == self._device_source(cfg):
            return self.device_choices.get(self.device_menu.currentText())
        return None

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
        cfg['run']['limit'] = self.limit.text()
        cfg['actions']['image'] = bool(self.image_enabled.isChecked())
        cfg['actions']['quick_phrase'] = False
        if cfg['actions']['image']:
            cfg['image'].update(
                album=self.album.text().strip() or 'My Documents',
                indices=self.photo_indices.values(),
                original=bool(self.original.isChecked()),
            )
        for kind, kf in self.keyword_filters.items():
            cfg['filters'][f'{kind}_enabled'] = bool(kf.checkbox.isChecked())
            cfg['filters'][f'{kind}_keywords'] = kf.tags.values()

        unit = self.salary_unit_menu.value()
        raw_min = self.salary_min.text().strip()
        raw_max = self.salary_max.text().strip()
        if unit == "元/天":
            cfg['filters']['min_daily_salary'] = raw_min
            cfg['filters']['max_daily_salary'] = raw_max
            try:
                cfg['filters']['min_monthly_salary_k'] = daily_to_monthly_k(float(raw_min)) if raw_min else None
            except ValueError:
                cfg['filters']['min_monthly_salary_k'] = None
            try:
                cfg['filters']['max_monthly_salary_k'] = daily_to_monthly_k(float(raw_max)) if raw_max else None
            except ValueError:
                cfg['filters']['max_monthly_salary_k'] = None
        else:
            cfg['filters']['min_monthly_salary_k'] = raw_min
            cfg['filters']['max_monthly_salary_k'] = raw_max
            try:
                cfg['filters']['min_daily_salary'] = monthly_k_to_daily(float(raw_min)) if raw_min else None
            except ValueError:
                cfg['filters']['min_daily_salary'] = None
            try:
                cfg['filters']['max_daily_salary'] = monthly_k_to_daily(float(raw_max)) if raw_max else None
            except ValueError:
                cfg['filters']['max_daily_salary'] = None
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
            for key, value in self._analysis_values.items():
                cfg['analysis'][key] = value
            cfg['analysis']['think'] = {'关闭': False, '开启': True, '模型默认': None}[self._ai_think_value]
        return normalize_config(cfg)

    def _commit_keyword_entries(self):
        ai_on = self._ai_enabled()
        for kind, kf in self.keyword_filters.items():
            if not (ai_on and kind in ('include', 'require_include')):
                kf.tags.commit_entry()

    def save(self, quiet=False):
        try:
            self._commit_keyword_entries()
            cfg = self._make_config()
            self._clear_invalid_borders()
            write_config(cfg)
            self.cfg = cfg
            self._loading = True
            try:
                self.limit.setText(str(cfg['run']['limit']))
                if cfg['actions']['image']:
                    self.photo_indices.set_values(cfg['image']['indices'], notify=False)
            finally:
                self._loading = False
            if not quiet:
                self._set_status("✓ 设置已保存", ACCENT)
            return True
        except (ValueError, OSError) as err:
            QMessageBox.critical(self, "配置无效", str(err))
            return False

    # --- Controls & Device Jobs ---
    def _update_today_success(self, count):
        self.today_success.set_count(count)

    def _update_probe_buttons(self):
        install_btn = self.probe_actions['probe_install']
        if self._component_status == 'latest':
            install_btn.setText("已是最新")
            set_button_variant(install_btn, "neutral")
            install_btn.setEnabled(False)
            self.probe_hint.set_badge("最新", "success")
        elif self._component_status == 'outdated':
            install_btn.setText("更新组件")
            set_button_variant(install_btn, "primary")
            self.probe_hint.set_badge("需更新", "accent")
        elif self._component_status == 'missing':
            install_btn.setText("安装组件")
            set_button_variant(install_btn, "secondary")
            self.probe_hint.set_badge("未安装", "neutral")
        else:
            install_btn.setText("安装组件")
            set_button_variant(install_btn, "secondary")
            self.probe_hint.set_badge("未连接", "neutral")

    def _update_controls(self, state):
        busy = self.closing or self.device_operation is not None or state['running']
        task_busy = self.closing or state['running']
        can_resume = not busy and state['can_resume']
        probe_ready = not busy and self.device_menu.currentText() in self.device_choices
        controls = (busy, task_busy, self.device_operation, state['running'],
                    state['stopping'], can_resume, probe_ready, self._component_status)
        if controls == self._last_controls:
            return
        self._last_controls = controls
        self.scan_btn.setEnabled(not busy)
        self.scan_btn.setText("检测中…" if self.device_operation == 'scan' else "检测设备")
        for control in (self.device_menu, self.pair_btn, self.wifi_connect_btn, self.start_btn):
            control.setEnabled(not busy)
        self.mode_menu.setEnabled(not task_busy)
        self.expectations_box.setEnabled(not task_busy)
        self.list_screen_cb.setEnabled(not task_busy)
        if task_busy:
            self.fast_apply_cb.setEnabled(False)
        else:
            self._sync_fast_apply_state()
        if self.setup_panel is not None:
            self.setup_panel.set_controls_enabled(not task_busy)
        self._model_label()
        self.resume_btn.setEnabled(can_resume)
        stop_active = bool(state['running'] and not state['stopping'])
        self.stop_btn.setEnabled(stop_active)
        set_button_variant(self.stop_btn, "danger" if stop_active else "neutral")
        for kind, control in self.probe_actions.items():
            if kind == 'probe_install' and self._component_status == 'latest':
                control.setEnabled(False)
            else:
                control.setEnabled(probe_ready)
        updating_reader = self.device_operation in ('probe_check', *PROBE_ACTIONS)
        for radio in self.reader_buttons.values():
            radio.setEnabled(not updating_reader)

    def _start_device_job(self, kind, cfg, status, job):
        state = CONTROLLER.snapshot()
        if self.closing or self.device_operation is not None or state['running']:
            return False
        self.cancel_qr_pairing()
        cancelled = threading.Event()
        source = self._device_source(cfg)
        self.device_cancel = cancelled
        self.device_operation = kind
        self._update_controls(state)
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

    def detect(self):
        try:
            device_cfg = self._device_config()
        except ValueError as err:
            QMessageBox.warning(self, "ADB 检测", str(err))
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

        self._start_device_job('scan', device_cfg, "正在检测设备…", job)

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
        title, status, _, action = PROBE_ACTIONS[kind]
        try:
            cfg = self._device_config()
        except ValueError as err:
            QMessageBox.warning(self, title, str(err))
            return
        selection = self._selected_device(cfg)
        if selection is None:
            QMessageBox.warning(self, title, "请使用当前 ADB 路径和端口检测或连接手机，再选择设备")
            return
        if kind == 'probe_uninstall' and QMessageBox.question(
            self, title, f"从以下手机卸载 BossApply 手机组件？\n\n{self.device_menu.currentText()}"
        ) != QMessageBox.Yes:
            return
        cfg['serial'], cfg['port'] = selection

        def job(adb, _cancelled):
            adb.connect()
            action(adb)

        self._start_device_job(kind, cfg, status, job)

    def _maybe_start_qr(self):
        if self.closing or self.active_tab != "设置" or not self._wifi_open:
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
                QMessageBox.warning(self, "扫码配对", str(err))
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
        try:
            cfg = self._device_config()
            address = self.pair_address.text().strip()
            code = self.pair_code.get().strip()
            AdbClient._wifi_endpoint(address)
            if len(code) != 6 or not code.isascii() or not code.isdigit():
                raise ValueError("配对码应为手机显示的 6 位数字")
        except ValueError as err:
            QMessageBox.warning(self, "WiFi 配对", str(err))
            return

        def job(adb, _cancelled):
            adb.pair_wifi(address, code)
            return self._paired_result(adb, adb.paired_endpoint)

        if self._start_device_job('pair', cfg, "正在 WiFi 配对…", job):
            self.pair_code.set('')

    def connect_wifi(self):
        try:
            cfg = self._device_config()
            address = self.wifi_address.text().strip()
            AdbClient._wifi_endpoint(address)
        except ValueError as err:
            QMessageBox.warning(self, "WiFi 连接", str(err))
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
            QMessageBox.critical(self, "配置无效", str(err))
            return
        if selection is None:
            QMessageBox.warning(self, "手机设备", "请使用当前 ADB 路径和端口检测或连接手机，再选择设备")
            return
        if not self.save(quiet=True):
            return
        run_cfg = copy.deepcopy(self.cfg)
        if run_cfg['ai']['enabled'] and not run_cfg['analysis'].get('model', '').strip():
            self._set_status('请先在“设置”中选择模型')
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
            QMessageBox.critical(self, "无法启动投递", str(err))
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
            QMessageBox.critical(self, "无法继续投递", str(err))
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
            self.wifi_status_badge.set_badge("已连接", "success")
            if self._wifi_open:
                self._set_wifi_expanded(False)
        else:
            self.wifi_status_badge.set_badge("未连接", "neutral")
            self._component_status = None
            self._update_probe_buttons()

    def _handle_device_result(self, kind, source, result, error):
        if kind == 'qr_image':
            token, image = result
            if self.closing or token.is_set() or self._qr_cancel is not token:
                return
            pix = _pil_to_qpixmap(image).scaled(144, 144, Qt.KeepAspectRatio, Qt.FastTransformation)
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
                if self.active_tab == "设置" and self._wifi_open:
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
                self._update_probe_buttons()
                self._set_status("无法检测手机组件，使用 ADB 命令")
            else:
                self._component_status = result if result in ('missing', 'outdated', 'latest') else ('latest' if result else 'missing')
                usable = self._component_status == 'latest'
                self._apply_detected_reader('component' if usable else 'command')
                self._update_probe_buttons()
                self._set_status("已启用手机组件" if usable else "使用 ADB 命令", SUCCESS_TEXT)
            self._last_controls = None
            return
        if kind in PROBE_ACTIONS:
            title, _, status, _ = PROBE_ACTIONS[kind]
            if error is None:
                installed = kind == 'probe_install'
                self._component_status = 'latest' if installed else 'missing'
                self._apply_detected_reader('component' if installed else 'command')
                self._update_probe_buttons()
                self._set_status(status, SUCCESS_TEXT)
                self._last_controls = None
            else:
                self._set_status(f"{title}失败", DANGER)
                QMessageBox.warning(self, title, str(error))
            return
        if cancelled:
            return
        if error is not None:
            if kind == 'scan':
                self._show_devices(None, {}, None)
            title = {'scan': "ADB 检测", 'qr': "扫码配对", 'pair': "WiFi 配对", 'connect': "WiFi 连接"}[kind]
            self._set_status(f"{title}失败", DANGER)
            QMessageBox.warning(self, title, str(error))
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
                self._set_status(f"已检测到 {len(devices)} 台设备", SUCCESS_TEXT)
            return

        serial, port, warning = result
        if serial is None:
            self._set_status("已配对，请用连接地址手动连接")
            if warning:
                QMessageBox.warning(self, "WiFi 自动连接未完成", warning)
            return
        devices = dict(self.device_choices) if self.device_source == source else {}
        device = (serial, port)
        name = next((name for name, choice in devices.items() if choice == device),
                    f"Android · {serial}  (ADB {port})")
        devices[name] = device
        self._show_devices(source, devices, name)
        if not self._check_device_component():
            self._set_status(f"WiFi 已连接 · {serial}", SUCCESS_TEXT)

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
        if self.closing and not state['running'] and self.device_operation is None and not setup_busy:
            if self.setup_panel is not None:
                self.setup_panel.shutdown()
            self._poll_timer.stop()
            self.close()
            return
        self._update_controls(state)
        self._update_today_success(state['today_success'])

        if state['can_resume']:
            mode = {'delivery': '普通投递', 'ai_delivery': 'AI 投递', 'analysis': '只分析'}.get(state['mode'], '投递')
            threshold = (state.get('resume_settings') or {}).get('pass_threshold')
            original = mode + (f'，阈值 {threshold:g}' if threshold is not None else '')
            notice = f'暂停任务：{original}。继续沿用原任务设置；修改后请点“开始投递”创建新任务。'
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
        text = (f"已检查 {n}/{limit} · 通过 {counts.get('pass', 0)} · 跳过 {counts.get('skip', 0)} · "
                f"待定 {counts.get('review', 0)} · 失败 {counts.get('failure', 0)}") if analysis else f"本次任务 {n} / {limit}"
        if state.get('mode') == 'ai_delivery':
            text = (f"已投递 {n} / {limit} · 已检查 {state['checked']} · "
                    f"跳过 {counts.get('skip', 0)} · 失败 {counts.get('failure', 0)}")
        if text != self._last_progress_count:
            self.progress_count.setText(text)
            self._last_progress_count = text

        resume_text = '继续只分析' if analysis else '继续投递'
        if resume_text != self._last_resume_btn_text:
            self.resume_btn.setText(resume_text)
            self._last_resume_btn_text = resume_text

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
                progress_text += "，可继续分析" if analysis else "，可继续投递"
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
        if state['running'] or self.device_operation is not None or setup_busy:
            event.ignore()
            return
        if self.setup_panel is not None:
            self.setup_panel.shutdown()
        self._poll_timer.stop()
        event.accept()


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyleSheet(APP_QSS)
    try:
        cfg = read_config()
    except (OSError, ValueError) as err:
        QMessageBox.critical(None, "无法读取设置", str(err))
        return
    window = Desktop(cfg)
    window.show()
    app.exec()


if __name__ == '__main__':
    main()
