"""Shared PySide6 theme tokens, QSS stylesheet, and reusable UI widgets for BossApply."""
import sys

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QWheelEvent
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QHBoxLayout, QLabel, QLayout, QPlainTextEdit,
    QPushButton, QSizePolicy, QWidget,
)

# Color palette
BG = "#F5F7FB"
WHITE = "#FFFFFF"
TEXT = "#162033"
MUTED = "#4B5563"
ACCENT = "#2563EB"
ACCENT_HOVER = "#1D4ED8"
ACCENT_SOFT = "#EAF1FF"
ACCENT_SOFT_HOVER = "#D9E7FF"
SUCCESS = "#16A34A"
SUCCESS_SOFT = "#DCFCE7"
SUCCESS_TEXT = "#188264"
DANGER = "#C24141"
DANGER_SOFT = "#FEE2E2"
DANGER_SOFT_HOVER = "#FECACA"
DANGER_TEXT = "#B91C1C"
ERROR_BORDER = "#DC2626"
NEUTRAL_BG = "#F0F2F6"
NEUTRAL_HOVER = "#E1E6EF"
BORDER = "#E5E9F0"
SURFACE = "#F2F5FA"
SEGMENT_BG = "#E9EDF3"
SEGMENT_HOVER = "#DFE5EE"
LOG_BG = "#EDF2F8"

FONT_FAMILY = "Microsoft YaHei UI" if sys.platform == "win32" else "Noto Sans CJK SC"

APP_QSS = f"""
QWidget {{
    font-family: "{FONT_FAMILY}";
    font-size: 13px;
    color: {TEXT};
}}
QMainWindow, QDialog {{
    background-color: {BG};
}}
QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px 0;
}}
QScrollBar::handle:vertical {{
    background: #CBD5E1;
    border-radius: 4px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{
    background: #94A3B8;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    height: 0px;
}}
QFrame#TopBar {{
    background-color: {WHITE};
    border-bottom: 1px solid {BORDER};
}}
QFrame#Card {{
    background-color: {WHITE};
    border: 1px solid {BORDER};
    border-radius: 14px;
}}
QFrame#Divider {{
    background-color: {BORDER};
    max-height: 1px;
    min-height: 1px;
}}
QLabel[role="title"] {{
    font-size: 15px;
    font-weight: 700;
    color: {TEXT};
}}
QLabel[role="brand"] {{
    font-size: 17px;
    font-weight: 700;
    color: {TEXT};
}}
QLabel[role="muted"] {{
    color: {MUTED};
    font-size: 12px;
}}
QLabel[role="field"] {{
    color: {MUTED};
    font-size: 13px;
}}
QLineEdit {{
    background-color: {WHITE};
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 5px 10px;
    min-height: 20px;
    color: {TEXT};
    selection-background-color: {ACCENT_SOFT};
    selection-color: {TEXT};
}}
QLineEdit:focus {{
    border: 1px solid {ACCENT};
}}
QLineEdit:disabled {{
    background-color: {SURFACE};
    color: #9CA3AF;
}}
QLineEdit[invalid="true"] {{
    border: 1.5px solid {ERROR_BORDER};
}}
QPlainTextEdit {{
    background-color: {WHITE};
    border: 1px solid {BORDER};
    border-radius: 9px;
    padding: 6px 8px;
    color: {TEXT};
    selection-background-color: {ACCENT_SOFT};
    selection-color: {TEXT};
}}
QPlainTextEdit:focus {{
    border: 1px solid {ACCENT};
}}
QPlainTextEdit:disabled {{
    background-color: {SURFACE};
    color: #6B7280;
}}
QPlainTextEdit#LogBox {{
    background-color: {LOG_BG};
    border: none;
    border-radius: 9px;
    padding: 8px 10px;
    font-size: 13px;
}}
QComboBox {{
    background-color: {SURFACE};
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 5px 10px;
    min-height: 22px;
    color: {TEXT};
}}
QComboBox:hover {{
    border-color: #CBD5E1;
}}
QComboBox:disabled {{
    color: #9CA3AF;
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
}}
QComboBox QAbstractItemView {{
    background-color: {WHITE};
    border: 1px solid {BORDER};
    border-radius: 8px;
    selection-background-color: {ACCENT_SOFT};
    selection-color: {ACCENT};
    outline: 0;
    padding: 4px;
}}
QPushButton {{
    border: none;
    border-radius: 8px;
    padding: 6px 14px;
    font-weight: 600;
    background-color: {NEUTRAL_BG};
    color: {TEXT};
}}
QPushButton:hover {{
    background-color: {NEUTRAL_HOVER};
}}
QPushButton:disabled {{
    background-color: {NEUTRAL_BG};
    color: #9CA3AF;
}}
QPushButton[variant="primary"] {{
    background-color: {ACCENT};
    color: {WHITE};
}}
QPushButton[variant="primary"]:hover {{
    background-color: {ACCENT_HOVER};
}}
QPushButton[variant="primary"]:disabled {{
    background-color: #93C5FD;
    color: {WHITE};
}}
QPushButton[variant="secondary"] {{
    background-color: {ACCENT_SOFT};
    color: {ACCENT};
}}
QPushButton[variant="secondary"]:hover {{
    background-color: {ACCENT_SOFT_HOVER};
}}
QPushButton[variant="secondary"]:disabled {{
    background-color: {NEUTRAL_BG};
    color: #9CA3AF;
}}
QPushButton[variant="danger"] {{
    background-color: {DANGER_SOFT};
    color: {DANGER_TEXT};
}}
QPushButton[variant="danger"]:hover {{
    background-color: {DANGER_SOFT_HOVER};
}}
QPushButton[variant="danger"]:disabled {{
    background-color: {NEUTRAL_BG};
    color: #9CA3AF;
}}
QPushButton[variant="ghost"] {{
    background-color: transparent;
    color: {MUTED};
    font-weight: 500;
}}
QPushButton[variant="ghost"]:hover {{
    background-color: {SURFACE};
    color: {TEXT};
}}
QPushButton[variant="chip"] {{
    background-color: {ACCENT_SOFT};
    color: {ACCENT};
    border-radius: 7px;
    padding: 3px 9px;
    font-size: 12px;
    font-weight: 500;
}}
QPushButton[variant="chip"]:hover {{
    background-color: {ACCENT_SOFT_HOVER};
}}
QPushButton[variant="chip"]:disabled {{
    background-color: {NEUTRAL_BG};
    color: #9CA3AF;
}}
QPushButton[variant="index_chip"] {{
    background-color: {ACCENT_SOFT};
    color: {ACCENT};
    border-radius: 13px;
    padding: 0px 8px;
    font-size: 12px;
    font-weight: 700;
    min-width: 26px;
    min-height: 26px;
    max-height: 26px;
}}
QPushButton[variant="index_chip"]:hover {{
    background-color: {DANGER_SOFT};
    color: {DANGER_TEXT};
}}
QCheckBox, QRadioButton {{
    spacing: 6px;
    color: {TEXT};
}}
QCheckBox:disabled, QRadioButton:disabled {{
    color: #9CA3AF;
}}
QProgressBar {{
    background-color: #DDE5F2;
    border: none;
    border-radius: 3px;
    max-height: 7px;
    min-height: 7px;
}}
QProgressBar::chunk {{
    background-color: {ACCENT};
    border-radius: 3px;
}}
QFrame#SegmentedTrack {{
    background-color: {SEGMENT_BG};
    border-radius: 8px;
    padding: 2px;
}}
QPushButton[segment="true"] {{
    background-color: transparent;
    color: {MUTED};
    border-radius: 6px;
    padding: 4px 14px;
    font-weight: 600;
}}
QPushButton[segment="true"]:hover {{
    background-color: {SEGMENT_HOVER};
    color: {TEXT};
}}
QPushButton[segment="true"]:checked {{
    background-color: {WHITE};
    color: {TEXT};
}}
QPushButton[segment="true"]:disabled {{
    color: #9CA3AF;
}}
"""


def set_button_variant(button: QPushButton, variant: str):
    button.setProperty("variant", variant)
    button.style().unpolish(button)
    button.style().polish(button)


def make_button(text: str, variant: str = "neutral", *, height: int = 32, width: int | None = None,
                on_click=None) -> QPushButton:
    btn = QPushButton(text)
    btn.setCursor(Qt.PointingHandCursor)
    btn.setFixedHeight(height)
    if width is not None:
        btn.setFixedWidth(width)
    btn.setProperty("variant", variant)
    if on_click is not None:
        btn.clicked.connect(on_click)
    return btn


def make_card(parent=None) -> QFrame:
    frame = QFrame(parent)
    frame.setObjectName("Card")
    return frame


def make_divider() -> QFrame:
    line = QFrame()
    line.setObjectName("Divider")
    return line


class StatusBadge(QLabel):
    """Compact rounded status pill badge."""

    _STYLES = {
        "neutral": (NEUTRAL_BG, MUTED),
        "success": (SUCCESS_SOFT, SUCCESS_TEXT),
        "accent": (ACCENT_SOFT, ACCENT),
        "danger": (DANGER_SOFT, DANGER_TEXT),
    }

    def __init__(self, text: str = "", style: str = "neutral", parent=None):
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignCenter)
        self.set_badge(text, style)

    def set_badge(self, text: str, style: str = "neutral"):
        bg, fg = self._STYLES.get(style, self._STYLES["neutral"])
        self.setText(text)
        self.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border-radius: 6px;"
            "padding: 3px 9px; font-size: 12px; font-weight: 600;"
        )


class SegmentedControl(QFrame):
    """Gray-track, white-active-pill segmented selector."""

    changed = Signal(str)

    def __init__(self, options: list[str], initial: str | None = None, *, height: int = 34, parent=None):
        super().__init__(parent)
        self.setObjectName("SegmentedTrack")
        self.setFixedHeight(height)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        self._value = initial if initial in options else options[0]

        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(2)
        for text in options:
            btn = QPushButton(text, self)
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setProperty("segment", "true")
            btn.setFixedHeight(height - 6)
            if text == self._value:
                btn.setChecked(True)
            self._group.addButton(btn)
            layout.addWidget(btn)
            self._buttons[text] = btn
        self._group.buttonClicked.connect(self._on_clicked)

    def _on_clicked(self, btn: QPushButton):
        text = btn.text()
        if text != self._value:
            self._value = text
            self.changed.emit(text)

    def value(self) -> str:
        return self._value

    def set_value(self, text: str, *, emit: bool = False):
        if text not in self._buttons:
            return
        changed = text != self._value
        self._value = text
        self._buttons[text].setChecked(True)
        if emit and changed:
            self.changed.emit(text)

    def values(self) -> list[str]:
        return list(self._buttons.keys())

    def setEnabled(self, enabled: bool):
        super().setEnabled(enabled)
        for btn in self._buttons.values():
            btn.setEnabled(enabled)


class FocusAwarePlainTextEdit(QPlainTextEdit):
    """QPlainTextEdit that only captures mouse wheel when focused, and supports Enter-to-commit."""

    committed = Signal()
    ctrl_enter_pressed = Signal()

    def __init__(self, *, require_focus_for_wheel: bool = True, enter_commits: bool = False, parent=None):
        super().__init__(parent)
        self._require_focus_for_wheel = require_focus_for_wheel
        self._enter_commits = enter_commits

    def wheelEvent(self, event: QWheelEvent):
        if self._require_focus_for_wheel and not self.hasFocus():
            event.ignore()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event: QKeyEvent):
        key = event.key()
        mods = event.modifiers()
        if key in (Qt.Key_Return, Qt.Key_Enter):
            if mods & Qt.ControlModifier:
                self.ctrl_enter_pressed.emit()
                return
            if self._enter_commits and not (mods & Qt.ShiftModifier):
                self.clearFocus()
                self.committed.emit()
                return
        super().keyPressEvent(event)


class FlowLayout(QLayout):
    """Standard Qt flow-wrapping layout for tag chips (zero flicker, native DPI)."""

    def __init__(self, parent=None, h_spacing: int = 6, v_spacing: int = 6):
        super().__init__(parent)
        self._items = []
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        m = self.contentsMargins()
        effective = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0
        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._h_spacing
            if next_x - self._h_spacing > effective.right() and line_height > 0:
                x = effective.x()
                y += line_height + self._v_spacing
                next_x = x + hint.width() + self._h_spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + m.bottom()
