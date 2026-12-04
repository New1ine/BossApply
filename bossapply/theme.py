"""Shared PySide6 theme tokens, QSS stylesheet, and reusable UI widgets for BossApply."""
from pathlib import Path
import sys

from PySide6.QtCore import (
    Property, QEasingCurve, QEvent, QPoint, QPropertyAnimation, QRect, QRectF,
    QSize, Qt, Signal,
)
from PySide6.QtGui import (
    QColor, QFontMetrics, QKeyEvent, QPainter, QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractButton, QButtonGroup, QComboBox, QFrame, QHBoxLayout, QLabel,
    QLayout, QLineEdit, QPlainTextEdit, QPushButton, QSizePolicy,
    QStackedWidget, QVBoxLayout, QWidget,
)

# Tailwind Slate palette + single blue accent
WHITE = "#FFFFFF"
SLATE_50 = "#F8FAFC"
SLATE_100 = "#F1F5F9"
SLATE_200 = "#E2E8F0"
SLATE_300 = "#CBD5E1"
SLATE_400 = "#94A3B8"
SLATE_500 = "#64748B"
SLATE_600 = "#475569"
SLATE_700 = "#334155"
SLATE_900 = "#0F172A"

ACCENT = "#2563EB"
ACCENT_HOVER = "#1D4ED8"
ACCENT_SOFT = "#EFF6FF"
ACCENT_DISABLED = "#93C5FD"

SUCCESS = "#16A34A"
DANGER = "#DC2626"

# Semantic aliases
BG = SLATE_50
TEXT = SLATE_900
MUTED = SLATE_500
SUBTLE = SLATE_400
BORDER = SLATE_200
SURFACE = SLATE_100

# Unified spacing, radii, and heights
SPACE_1 = 4
SPACE_2 = 8
SPACE_3 = 12
SPACE_4 = 16
SPACE_6 = 24

RADIUS_CONTROL = 8
RADIUS_CARD = 12

HEIGHT_CONTROL = 32
HEIGHT_PRIMARY = 40

MAX_KEYWORDS = 8

FONT_FAMILY = "Microsoft YaHei UI" if sys.platform == "win32" else "Noto Sans CJK SC"
MONO_FONT_FAMILY = "Consolas" if sys.platform == "win32" else "DejaVu Sans Mono"


def _asset_path(filename: str) -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        bundled = Path(sys._MEIPASS) / "bossapply" / "assets" / filename
        if bundled.is_file():
            return bundled
    return Path(__file__).resolve().parent / "assets" / filename


CHECK_SVG_URL = _asset_path("check.svg").as_posix()
APP_ICON_PATH = str(_asset_path("app_icon.ico" if sys.platform == "win32" else "app_icon.png"))

APP_QSS = f"""
QWidget {{
    font-family: "{FONT_FAMILY}";
    font-size: 13px;
    font-weight: 400;
    color: {SLATE_900};
}}
QMainWindow, QDialog {{
    background-color: {SLATE_50};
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
    background: {SLATE_300};
    border-radius: 4px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{
    background: {SLATE_400};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    height: 0px;
}}

/* Containers */
QFrame#TopBar {{
    background-color: {WHITE};
    border-bottom: 1px solid {SLATE_200};
}}
QFrame#BottomBar {{
    background-color: {WHITE};
    border-top: 1px solid {SLATE_200};
}}
QFrame#Card {{
    background-color: {WHITE};
    border: 1px solid {SLATE_200};
    border-radius: {RADIUS_CARD}px;
}}
QFrame#Divider {{
    background-color: {SLATE_200};
    max-height: 1px;
    min-height: 1px;
}}
QFrame#DrawerScrim {{
    background-color: rgba(15, 23, 42, 20);
}}
QFrame#DrawerPanel {{
    background-color: {WHITE};
    border-left: 1px solid {SLATE_200};
}}
QFrame#ProgressRing {{
    background-color: {SLATE_100};
    border-radius: 16px;
}}
QFrame#DevicePill {{
    background-color: {SLATE_100};
    border-radius: 16px;
}}
QFrame#DevicePill:hover {{
    background-color: {SLATE_200};
}}
QFrame#QrBox {{
    background-color: {SLATE_50};
    border: 1px solid {SLATE_200};
    border-radius: {RADIUS_CARD}px;
}}
QLabel#QrImage {{
    background-color: {WHITE};
    border-radius: {RADIUS_CONTROL}px;
    border: none;
}}
QFrame#InlineConfirm {{
    background-color: {SLATE_50};
    border: 1px solid {SLATE_200};
    border-radius: {RADIUS_CONTROL}px;
}}

/* Typography */
QLabel[role="brand"] {{
    font-size: 18px;
    font-weight: 600;
    color: {SLATE_900};
}}
QLabel[role="title"] {{
    font-size: 15px;
    font-weight: 600;
    color: {SLATE_900};
}}
QLabel[role="section"] {{
    font-size: 13px;
    font-weight: 600;
    color: {SLATE_900};
}}
QLabel[role="field"] {{
    font-size: 13px;
    font-weight: 400;
    color: {SLATE_700};
}}
QLabel[role="muted"] {{
    font-size: 12px;
    font-weight: 400;
    color: {SLATE_500};
}}
QLabel[role="subtle"] {{
    font-size: 12px;
    font-weight: 400;
    color: {SLATE_400};
}}
QLabel[role="error"] {{
    font-size: 12px;
    font-weight: 400;
    color: {DANGER};
}}
QLabel[role="success"] {{
    font-size: 12px;
    font-weight: 500;
    color: {SUCCESS};
}}
QLabel[role="status_msg"] {{
    font-size: 12px;
    font-weight: 400;
    color: {SLATE_500};
}}
QLabel[role="status_msg"][tone="success"] {{
    color: {SUCCESS};
}}
QLabel[role="status_msg"][tone="danger"] {{
    color: {DANGER};
}}
QLabel[role="status_msg"][tone="accent"] {{
    color: {ACCENT};
}}
QLabel[role="ring_value"] {{
    font-size: 13px;
    font-weight: 500;
    color: {SLATE_900};
    background: transparent;
}}
QLabel[role="ring_value"][tone="accent"] {{
    color: {ACCENT};
}}
QLabel[role="ring_value"][tone="success"] {{
    color: {SUCCESS};
}}
QLabel[role="ring_value"][tone="muted"] {{
    color: {SLATE_500};
}}
QLabel[role="pill_text"] {{
    font-size: 12px;
    font-weight: 500;
    color: {SLATE_700};
    background: transparent;
}}
QLabel[role="pill_text"][tone="muted"] {{
    color: {SLATE_500};
}}
QLabel[role="status_dot"] {{
    font-size: 10px;
    color: {SLATE_400};
    background: transparent;
}}
QLabel[role="status_dot"][tone="success"] {{
    color: {SUCCESS};
}}
QLabel[role="status_dot"][tone="danger"] {{
    color: {DANGER};
}}
QLabel[role="status_dot"][tone="accent"] {{
    color: {ACCENT};
}}
QLabel[role="status_text"] {{
    font-size: 12px;
    font-weight: 500;
    color: {SLATE_500};
    background: transparent;
}}
QLabel[role="status_text"][tone="success"] {{
    color: {SUCCESS};
}}
QLabel[role="status_text"][tone="danger"] {{
    color: {DANGER};
}}
QLabel[role="status_text"][tone="accent"] {{
    color: {ACCENT};
}}

/* InfoField (Profile Card) */
QFrame#InfoField {{
    background-color: {SLATE_50};
    border: 1px solid {SLATE_200};
    border-radius: 10px;
}}
QFrame#InfoField[hovered="true"] {{
    border-color: {SLATE_300};
}}
QFrame#InfoField[editing="true"] {{
    background-color: {WHITE};
    border-color: {ACCENT};
}}
QLabel[role="info_label"] {{
    font-size: 12px;
    font-weight: 400;
    color: {SLATE_500};
    background: transparent;
}}
QLabel[role="info_value"] {{
    font-size: 20px;
    font-weight: 600;
    color: {SLATE_900};
    background: transparent;
}}
QLabel[role="info_value"][empty="true"] {{
    font-size: 16px;
    font-weight: 500;
    color: {SLATE_400};
}}
QLabel[role="info_unit"] {{
    font-size: 13px;
    font-weight: 400;
    color: {SLATE_500};
    background: transparent;
}}
QLabel[role="info_dash"] {{
    font-size: 18px;
    font-weight: 400;
    color: {SLATE_400};
    background: transparent;
}}
QPushButton[variant="info_pencil"] {{
    background-color: transparent;
    color: {SLATE_400};
    border: none;
    border-radius: 4px;
    padding: 0px;
    font-size: 12px;
    font-weight: 400;
}}
QPushButton[variant="info_pencil"]:hover {{
    color: {ACCENT};
    background-color: {SLATE_200};
}}
QLineEdit[role="info_edit"] {{
    background-color: transparent;
    border: none;
    border-bottom: 2px solid {ACCENT};
    border-radius: 0px;
    padding: 0px 2px;
    min-height: 24px;
    font-size: 20px;
    font-weight: 600;
    color: {SLATE_900};
    selection-background-color: {ACCENT_SOFT};
    selection-color: {SLATE_900};
}}
QLineEdit[role="info_edit"]:focus {{
    border: none;
    border-bottom: 2px solid {ACCENT};
}}
QLineEdit[role="info_edit"][invalid="true"] {{
    border: none;
    border-bottom: 2px solid {DANGER};
}}

/* KeywordRow */
QFrame#KeywordRow {{
    background-color: transparent;
    border-radius: {RADIUS_CONTROL}px;
}}
QFrame#KeywordRow[hovered="true"], QFrame#KeywordRow[editing="true"] {{
    background-color: {SLATE_50};
}}
QLabel[role="kw_group"] {{
    font-size: 12px;
    font-weight: 400;
    color: {SLATE_500};
    background: transparent;
}}
QLabel[role="kw_tag"] {{
    background-color: {SLATE_100};
    color: {SLATE_700};
    border-radius: 12px;
    padding: 0px 10px;
    font-size: 12px;
    font-weight: 400;
}}
QLabel[role="kw_empty"] {{
    color: {SLATE_400};
    font-size: 12px;
    font-weight: 400;
    background: transparent;
}}
QPushButton[variant="kw_tag"] {{
    background-color: {SLATE_100};
    color: {SLATE_700};
    border: none;
    border-radius: 12px;
    padding: 0px 10px;
    font-size: 12px;
    font-weight: 400;
}}
QPushButton[variant="kw_tag"]:hover {{
    background-color: {SLATE_200};
    color: {DANGER};
}}
QPushButton[variant="kw_tag"]:disabled {{
    background-color: {SLATE_100};
    color: {SLATE_400};
}}
QPushButton[variant="kw_add"] {{
    background-color: {SLATE_100};
    color: {SLATE_500};
    border: none;
    border-radius: 12px;
    padding: 0px 8px;
    font-size: 12px;
    font-weight: 500;
}}
QPushButton[variant="kw_add"]:hover {{
    background-color: {SLATE_200};
    color: {SLATE_900};
}}
QLineEdit[role="kw_input"] {{
    background-color: {WHITE};
    border: 1px solid {SLATE_200};
    border-radius: 12px;
    padding: 0px 10px;
    min-height: 22px;
    font-size: 12px;
    color: {SLATE_900};
}}
QLineEdit[role="kw_input"]:focus {{
    border: 1px solid {ACCENT};
}}

/* Inputs */
QLineEdit {{
    background-color: {WHITE};
    border: 1px solid {SLATE_200};
    border-radius: {RADIUS_CONTROL}px;
    padding: 4px 10px;
    min-height: 22px;
    color: {SLATE_900};
    selection-background-color: {ACCENT_SOFT};
    selection-color: {SLATE_900};
}}
QLineEdit:hover {{
    border-color: {SLATE_300};
}}
QLineEdit:focus {{
    border: 1px solid {ACCENT};
}}
QLineEdit:disabled {{
    background-color: {SLATE_100};
    color: {SLATE_400};
}}
QLineEdit[invalid="true"] {{
    border: 1px solid {DANGER};
}}
QLineEdit[role="pin"] {{
    padding: 0px;
    font-size: 14px;
    font-weight: 600;
}}

QPlainTextEdit {{
    background-color: {WHITE};
    border: 1px solid {SLATE_200};
    border-radius: {RADIUS_CONTROL}px;
    padding: 8px 10px;
    color: {SLATE_900};
    selection-background-color: {ACCENT_SOFT};
    selection-color: {SLATE_900};
}}
QPlainTextEdit:hover {{
    border-color: {SLATE_300};
}}
QPlainTextEdit:focus {{
    border: 1px solid {ACCENT};
}}
QPlainTextEdit:disabled {{
    background-color: {SLATE_100};
    color: {SLATE_500};
}}
QPlainTextEdit#LogBox {{
    background-color: {SLATE_100};
    border: none;
    border-radius: {RADIUS_CONTROL}px;
    padding: 8px 12px;
    font-family: "{MONO_FONT_FAMILY}", monospace;
    font-size: 12px;
    color: {SLATE_700};
}}

QComboBox {{
    background-color: {WHITE};
    border: 1px solid {SLATE_200};
    border-radius: {RADIUS_CONTROL}px;
    padding: 4px 10px;
    min-height: 22px;
    color: {SLATE_900};
}}
QComboBox:hover {{
    border-color: {SLATE_300};
}}
QComboBox:focus {{
    border-color: {ACCENT};
}}
QComboBox:disabled {{
    background-color: {SLATE_100};
    color: {SLATE_400};
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
}}
QComboBox QAbstractItemView {{
    background-color: {WHITE};
    border: 1px solid {SLATE_200};
    border-radius: {RADIUS_CONTROL}px;
    selection-background-color: {ACCENT_SOFT};
    selection-color: {ACCENT};
    outline: 0;
    padding: 4px;
}}

/* Buttons */
QPushButton {{
    border: 1px solid {SLATE_200};
    border-radius: {RADIUS_CONTROL}px;
    padding: 4px 12px;
    font-weight: 500;
    background-color: {WHITE};
    color: {SLATE_700};
}}
QPushButton:hover {{
    background-color: {SLATE_50};
    border-color: {SLATE_300};
}}
QPushButton:disabled {{
    background-color: {SLATE_50};
    color: {SLATE_400};
    border-color: {SLATE_200};
}}
QPushButton[variant="primary"] {{
    background-color: {ACCENT};
    border: 1px solid {ACCENT};
    color: {WHITE};
}}
QPushButton[variant="primary"]:hover {{
    background-color: {ACCENT_HOVER};
    border-color: {ACCENT_HOVER};
}}
QPushButton[variant="primary"]:disabled {{
    background-color: {ACCENT_DISABLED};
    border-color: {ACCENT_DISABLED};
    color: {WHITE};
}}
QPushButton[variant="secondary"] {{
    background-color: {WHITE};
    border: 1px solid {SLATE_200};
    color: {SLATE_700};
}}
QPushButton[variant="secondary"]:hover {{
    background-color: {SLATE_50};
    border-color: {SLATE_300};
    color: {SLATE_900};
}}
QPushButton[variant="secondary"]:disabled {{
    background-color: {SLATE_50};
    color: {SLATE_400};
    border-color: {SLATE_200};
}}
QPushButton[variant="ghost"] {{
    background-color: transparent;
    border: none;
    color: {SLATE_600};
    font-weight: 500;
    padding: 4px 8px;
}}
QPushButton[variant="ghost"]:hover {{
    background-color: {SLATE_100};
    color: {SLATE_900};
}}
QPushButton[variant="ghost"]:disabled {{
    color: {SLATE_400};
    background-color: transparent;
}}
QPushButton[variant="danger_text"] {{
    background-color: transparent;
    border: none;
    color: {SLATE_500};
    font-weight: 500;
    padding: 4px 8px;
}}
QPushButton[variant="danger_text"]:hover {{
    background-color: {SLATE_50};
    color: {DANGER};
}}
QPushButton[variant="danger_text"]:disabled {{
    color: {SLATE_400};
    background-color: transparent;
}}
QPushButton[variant="icon"] {{
    background-color: transparent;
    border: none;
    border-radius: {RADIUS_CONTROL}px;
    color: {SLATE_600};
    font-size: 16px;
    font-weight: 400;
    padding: 0px;
}}
QPushButton[variant="icon"]:hover {{
    background-color: {SLATE_100};
    color: {SLATE_900};
}}
QPushButton[variant="icon"][active="true"] {{
    background-color: {ACCENT_SOFT};
    color: {ACCENT};
}}
QPushButton[variant="model_link"] {{
    background-color: transparent;
    border: none;
    color: {SLATE_700};
    font-size: 13px;
    font-weight: 500;
    text-align: left;
    padding: 0px 4px;
}}
QPushButton[variant="model_link"]:hover {{
    color: {ACCENT};
}}
QPushButton[variant="model_link"][tone="muted"] {{
    color: {SLATE_500};
}}
QPushButton[variant="model_link"][tone="muted"]:hover {{
    color: {ACCENT};
}}
QPushButton[variant="log_toggle"] {{
    background-color: transparent;
    border: none;
    color: {SLATE_500};
    font-size: 12px;
    font-weight: 500;
    padding: 0px 4px;
    text-align: left;
}}
QPushButton[variant="log_toggle"]:hover {{
    color: {SLATE_900};
}}
QPushButton[variant="index_chip"] {{
    background-color: {SLATE_100};
    color: {SLATE_700};
    border: none;
    border-radius: 12px;
    padding: 0px 8px;
    font-size: 12px;
    font-weight: 500;
    min-width: 24px;
    min-height: 24px;
    max-height: 24px;
}}
QPushButton[variant="index_chip"]:hover {{
    background-color: {SLATE_200};
    color: {DANGER};
}}
QPushButton[variant="index_add"] {{
    background-color: {SLATE_100};
    color: {SLATE_500};
    border: none;
    border-radius: 12px;
    padding: 0px;
    font-size: 13px;
    font-weight: 500;
}}
QPushButton[variant="index_add"]:hover {{
    background-color: {SLATE_200};
    color: {SLATE_900};
}}

/* Custom CheckBox & RadioButton (no native Windows blue) */
QCheckBox, QRadioButton {{
    spacing: 8px;
    color: {SLATE_700};
    font-size: 13px;
    font-weight: 400;
}}
QCheckBox:disabled, QRadioButton:disabled {{
    color: {SLATE_400};
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid {SLATE_300};
    background-color: {WHITE};
}}
QCheckBox::indicator:hover {{
    border-color: {SLATE_400};
}}
QCheckBox::indicator:checked {{
    background-color: {ACCENT};
    border: 1px solid {ACCENT};
    image: url("{CHECK_SVG_URL}");
}}
QCheckBox::indicator:checked:hover {{
    background-color: {ACCENT_HOVER};
    border-color: {ACCENT_HOVER};
}}
QCheckBox::indicator:disabled {{
    background-color: {SLATE_100};
    border-color: {SLATE_200};
}}
QCheckBox::indicator:checked:disabled {{
    background-color: {ACCENT_DISABLED};
    border-color: {ACCENT_DISABLED};
    image: url("{CHECK_SVG_URL}");
}}
QRadioButton::indicator {{
    width: 14px;
    height: 14px;
    border-radius: 8px;
    border: 1px solid {SLATE_300};
    background-color: {WHITE};
}}
QRadioButton::indicator:hover {{
    border-color: {SLATE_400};
}}
QRadioButton::indicator:checked {{
    width: 6px;
    height: 6px;
    border-radius: 8px;
    border: 5px solid {ACCENT};
    background-color: {WHITE};
}}
QRadioButton::indicator:disabled {{
    background-color: {SLATE_100};
    border-color: {SLATE_200};
}}

/* Progress Bar */
QProgressBar {{
    background-color: {SLATE_200};
    border: none;
    border-radius: 3px;
    max-height: 6px;
    min-height: 6px;
}}
QProgressBar::chunk {{
    background-color: {ACCENT};
    border-radius: 3px;
}}

/* Segmented Control */
QFrame#SegmentedTrack {{
    background-color: {SLATE_100};
    border-radius: {RADIUS_CONTROL}px;
}}
QPushButton[segment="true"] {{
    background-color: transparent;
    border: none;
    color: {SLATE_500};
    border-radius: 6px;
    padding: 0px 12px;
    font-weight: 500;
}}
QPushButton[segment="true"]:hover {{
    color: {SLATE_900};
}}
QPushButton[segment="true"]:checked {{
    background-color: {WHITE};
    color: {ACCENT};
}}
QPushButton[segment="true"]:disabled {{
    color: {SLATE_400};
}}
"""


def repolish(widget: QWidget):
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


def set_widget_property(widget: QWidget, name: str, value):
    if widget.property(name) == value:
        return
    widget.setProperty(name, value)
    repolish(widget)


def set_button_variant(button: QPushButton, variant: str):
    set_widget_property(button, "variant", variant)


def make_button(
    text: str,
    variant: str = "secondary",
    *,
    height: int = HEIGHT_CONTROL,
    width: int | None = None,
    on_click=None,
) -> QPushButton:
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


class ToggleSwitch(QAbstractButton):
    """Custom-painted pill toggle switch (36x20) with 120ms knob slide animation."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(36, 20)
        self._offset = 0.0
        self._anim = QPropertyAnimation(self, b"knobOffset", self)
        self._anim.setDuration(120)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self.toggled.connect(self._animate)

    def _get_offset(self) -> float:
        return self._offset

    def _set_offset(self, val: float):
        self._offset = float(val)
        self.update()

    knobOffset = Property(float, _get_offset, _set_offset)

    def _animate(self, checked: bool):
        self._anim.stop()
        self._anim.setStartValue(self._offset)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def setChecked(self, checked: bool):
        was = self.isChecked()
        super().setChecked(checked)
        if not self.isVisible() or was == bool(checked):
            self._anim.stop()
            self._offset = 1.0 if checked else 0.0
            self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)

        track_color = QColor(ACCENT) if self.isChecked() else QColor(SLATE_300)
        if not self.isEnabled():
            track_color = QColor(ACCENT_DISABLED) if self.isChecked() else QColor(SLATE_200)
        p.setBrush(track_color)
        p.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 10.0, 10.0)

        knob_d = 16.0
        margin = 2.0
        travel = self.width() - knob_d - 2 * margin
        knob_x = margin + travel * self._offset
        p.setBrush(QColor(WHITE))
        p.drawEllipse(QRectF(knob_x, margin, knob_d, knob_d))


class ElidedLabel(QLabel):
    """Single-line QLabel that elides overflowing text with Qt.ElideMiddle."""

    def __init__(self, text: str = "", elide_mode=Qt.ElideMiddle, parent=None):
        super().__init__(parent)
        self._full_text = text
        self._elide_mode = elide_mode
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._update_elided()

    def setText(self, text: str):
        self._full_text = text or ""
        self._update_elided()

    def full_text(self) -> str:
        return self._full_text

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_elided()

    def _update_elided(self):
        width = max(24, self.contentsRect().width())
        metrics = QFontMetrics(self.font())
        elided = metrics.elidedText(self._full_text, self._elide_mode, width)
        super().setText(elided)


class SegmentedControl(QFrame):
    """Slate-100 track with white active pill and blue selected text."""

    changed = Signal(str)

    def __init__(self, options: list[str], initial: str | None = None, *, height: int = HEIGHT_CONTROL, parent=None):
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


class AdaptiveStackedWidget(QStackedWidget):
    """QStackedWidget whose sizeHint tracks the active page only."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        self.currentChanged.connect(self._sync_policies)

    def addWidget(self, w: QWidget) -> int:
        idx = super().addWidget(w)
        self._sync_policies(self.currentIndex())
        return idx

    def _sync_policies(self, current_idx: int):
        for i in range(self.count()):
            page = self.widget(i)
            if page is None:
                continue
            if i == current_idx:
                page.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
                page.setMaximumHeight(16777215)
            else:
                page.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
                page.setMaximumHeight(0)
        self.adjustSize()
        self.updateGeometry()

    def hasHeightForWidth(self):
        cur = self.currentWidget()
        return cur.hasHeightForWidth() if cur is not None else False

    def heightForWidth(self, width: int):
        cur = self.currentWidget()
        if cur is not None and cur.hasHeightForWidth():
            return cur.heightForWidth(width)
        return self.sizeHint().height()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.updateGeometry()

    def sizeHint(self):
        cur = self.currentWidget()
        if cur is None:
            return super().sizeHint()
        hint = cur.sizeHint()
        if cur.hasHeightForWidth() and self.width() > 0:
            return QSize(hint.width(), cur.heightForWidth(self.width()))
        return hint

    def minimumSizeHint(self):
        cur = self.currentWidget()
        if cur is None:
            return super().minimumSizeHint()
        hint = cur.minimumSizeHint()
        if cur.hasHeightForWidth() and self.width() > 0:
            return QSize(hint.width(), cur.heightForWidth(self.width()))
        return hint


class NoWheelComboBox(QComboBox):
    """QComboBox that ignores mouse wheel events to prevent accidental selection changes while scrolling."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)

    def wheelEvent(self, event: QWheelEvent):
        event.ignore()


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

    def __init__(self, parent=None, h_spacing: int = 8, v_spacing: int = 4):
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
        m = self.contentsMargins()
        total_w = 0
        max_h = 0
        visible = 0
        for item in self._items:
            w = item.widget()
            if w is not None and not w.isVisibleTo(self.parentWidget()):
                continue
            hint = item.sizeHint()
            if visible:
                total_w += self._h_spacing
            total_w += hint.width()
            max_h = max(max_h, hint.height())
            visible += 1
        return QSize(total_w + m.left() + m.right(), max_h + m.top() + m.bottom())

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
            w = item.widget()
            if w is not None and not w.isVisibleTo(self.parentWidget()):
                continue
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


def _format_num(value) -> str:
    if value is None or value == "":
        return ""
    num = float(value)
    return str(int(num)) if num.is_integer() else f"{num:g}"


class InfoField(QFrame):
    """Profile-card style metric with crisp boundary and zero-shift click-to-edit.

    Supports both range mode (e.g. 期望薪资: 10 – 25K) and single-value mode (e.g. 目标份数: 100 份).
    """

    committed = Signal()

    def __init__(
        self,
        label: str,
        *,
        unit: str = "",
        range_mode: bool = False,
        validator=None,
        min_width: int = 160,
        header_widget: QWidget | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setObjectName("InfoField")
        self.setAttribute(Qt.WA_Hover, True)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("点击修改")
        self.setFixedWidth(min_width)

        self._range_mode = range_mode
        self._unit = unit
        self._validator = validator
        self._editing = False
        self._active = True
        self._values: tuple[str, str] = ("", "")

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(4)

        # Header row: label + optional companion widget + always-present pencil
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self.title_label = QLabel(label, self)
        self.title_label.setProperty("role", "info_label")
        header.addWidget(self.title_label)
        header.addStretch(1)

        if header_widget is not None:
            header_widget.setParent(self)
            header.addWidget(header_widget)

        self.pencil_btn = QPushButton("✎", self)
        self.pencil_btn.setProperty("variant", "info_pencil")
        self.pencil_btn.setFixedSize(18, 18)
        self.pencil_btn.setCursor(Qt.PointingHandCursor)
        self.pencil_btn.setToolTip("修改")
        self.pencil_btn.clicked.connect(self.start_edit)
        header.addWidget(self.pencil_btn)
        root.addLayout(header)

        # Value stack (fixed height 28 so read-only <-> edit has zero vertical shift)
        self._stack = QStackedWidget(self)
        self._stack.setFixedHeight(28)

        # Page 0: Read-only display
        ro_page = QWidget(self._stack)
        ro_layout = QHBoxLayout(ro_page)
        ro_layout.setContentsMargins(0, 0, 0, 0)
        ro_layout.setSpacing(4)
        self.value_label = QLabel("", ro_page)
        self.value_label.setProperty("role", "info_value")
        ro_layout.addWidget(self.value_label, 0, Qt.AlignBottom)
        self.unit_label = QLabel(unit, ro_page)
        self.unit_label.setProperty("role", "info_unit")
        ro_layout.addWidget(self.unit_label, 0, Qt.AlignBottom)
        ro_layout.addStretch(1)
        self._stack.addWidget(ro_page)

        # Page 1: Inline edit
        ed_page = QWidget(self._stack)
        ed_layout = QHBoxLayout(ed_page)
        ed_layout.setContentsMargins(0, 0, 0, 0)
        ed_layout.setSpacing(4)

        self.first_edit = QLineEdit(ed_page)
        self.first_edit.setProperty("role", "info_edit")
        self.first_edit.setFixedHeight(26)
        self.first_edit.setFixedWidth(44 if range_mode else 64)
        self.first_edit.setAlignment(Qt.AlignCenter if range_mode else Qt.AlignLeft)
        self.first_edit.installEventFilter(self)
        self.first_edit.returnPressed.connect(self.commit_edit)
        ed_layout.addWidget(self.first_edit, 0, Qt.AlignBottom)

        self.second_edit: QLineEdit | None = None
        if range_mode:
            dash = QLabel("–", ed_page)
            dash.setProperty("role", "info_dash")
            ed_layout.addWidget(dash, 0, Qt.AlignBottom)

            self.second_edit = QLineEdit(ed_page)
            self.second_edit.setProperty("role", "info_edit")
            self.second_edit.setFixedHeight(26)
            self.second_edit.setFixedWidth(44)
            self.second_edit.setAlignment(Qt.AlignCenter)
            self.second_edit.installEventFilter(self)
            self.second_edit.returnPressed.connect(self.commit_edit)
            ed_layout.addWidget(self.second_edit, 0, Qt.AlignBottom)

        if unit:
            ed_unit = QLabel(unit, ed_page)
            ed_unit.setProperty("role", "info_unit")
            ed_layout.addWidget(ed_unit, 0, Qt.AlignBottom)
        ed_layout.addStretch(1)
        self._stack.addWidget(ed_page)

        root.addWidget(self._stack)

        # Inline error label (hidden unless validation fails)
        self.error_label = QLabel("", self)
        self.error_label.setProperty("role", "error")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        root.addWidget(self.error_label)

        self._render_readonly()

    def set_active(self, active: bool):
        self._active = bool(active)
        if not self._active and self._editing:
            self.cancel_edit()
        self.setEnabled(self._active)
        self.setCursor(Qt.PointingHandCursor if self._active else Qt.ArrowCursor)

    def is_editing(self) -> bool:
        return self._editing

    def set_value(self, value):
        self._values = (_format_num(value), "")
        self._render_readonly()

    def set_range(self, low, high):
        self._values = (_format_num(low), _format_num(high))
        self._render_readonly()

    def value_text(self) -> str:
        return self._values[0]

    def range_texts(self) -> tuple[str, str]:
        return self._values

    def _render_readonly(self):
        low, high = self._values
        if self._range_mode:
            if not low and not high:
                self.value_label.setText("不限")
                set_widget_property(self.value_label, "empty", "true")
                self.unit_label.hide()
            elif low and high:
                self.value_label.setText(f"{low} – {high}")
                set_widget_property(self.value_label, "empty", "false")
                self.unit_label.setText(self._unit)
                self.unit_label.setVisible(bool(self._unit))
            elif low:
                self.value_label.setText(low)
                set_widget_property(self.value_label, "empty", "false")
                self.unit_label.setText(f"{self._unit} 以上")
                self.unit_label.show()
            else:
                self.value_label.setText(high)
                set_widget_property(self.value_label, "empty", "false")
                self.unit_label.setText(f"{self._unit} 以内")
                self.unit_label.show()
        else:
            if not low:
                self.value_label.setText("不限")
                set_widget_property(self.value_label, "empty", "true")
                self.unit_label.hide()
            else:
                self.value_label.setText(low)
                set_widget_property(self.value_label, "empty", "false")
                self.unit_label.setText(self._unit)
                self.unit_label.setVisible(bool(self._unit))

    def _set_invalid_state(self, message: str = ""):
        invalid = bool(message)
        set_widget_property(self.first_edit, "invalid", "true" if invalid else "false")
        if self.second_edit is not None:
            set_widget_property(self.second_edit, "invalid", "true" if invalid else "false")
        if invalid:
            self.error_label.setText(message)
            self.error_label.show()
        else:
            self.error_label.clear()
            self.error_label.hide()

    def _install_outside_click_filter(self):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None and not getattr(self, "_app_filter_installed", False):
            app.installEventFilter(self)
            self._app_filter_installed = True

    def _remove_outside_click_filter(self):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None and getattr(self, "_app_filter_installed", False):
            app.removeEventFilter(self)
            self._app_filter_installed = False

    def start_edit(self):
        if not self._active or self._editing:
            return
        self._editing = True
        set_widget_property(self, "editing", "true")
        self._set_invalid_state("")
        self.first_edit.setText(self._values[0])
        if self.second_edit is not None:
            self.second_edit.setText(self._values[1])
        self._stack.setCurrentIndex(1)
        self._install_outside_click_filter()
        self.first_edit.setFocus()
        self.first_edit.selectAll()

    def cancel_edit(self):
        if not self._editing:
            return
        self._editing = False
        self._remove_outside_click_filter()
        set_widget_property(self, "editing", "false")
        self._set_invalid_state("")
        self._stack.setCurrentIndex(0)
        self._render_readonly()

    def commit_edit(self) -> bool:
        if not self._editing:
            return True
        low = self.first_edit.text().strip()
        high = self.second_edit.text().strip() if self.second_edit is not None else ""
        if self._validator is not None:
            try:
                normalized = self._validator(low, high) if self._range_mode else self._validator(low)
            except ValueError as err:
                self._set_invalid_state(str(err))
                return False
            if self._range_mode:
                low, high = _format_num(normalized[0]), _format_num(normalized[1])
            else:
                low, high = _format_num(normalized), ""
        changed = (low, high) != self._values
        self._values = (low, high)
        self._editing = False
        self._remove_outside_click_filter()
        set_widget_property(self, "editing", "false")
        self._set_invalid_state("")
        self._stack.setCurrentIndex(0)
        self._render_readonly()
        if changed:
            self.committed.emit()
        return True

    def hideEvent(self, event):
        self._remove_outside_click_filter()
        super().hideEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._active and not self._editing and self.rect().contains(event.pos()):
            self.start_edit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.start_edit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def enterEvent(self, event):
        if self._active and not self._editing:
            set_widget_property(self, "hovered", "true")
        super().enterEvent(event)

    def leaveEvent(self, event):
        set_widget_property(self, "hovered", "false")
        super().leaveEvent(event)

    def eventFilter(self, obj, event):
        etype = event.type()
        if self._editing and etype == QEvent.MouseButtonPress:
            local_pos = self.mapFromGlobal(event.globalPosition().toPoint())
            if not self.rect().contains(local_pos):
                self.commit_edit()
                return False
        if obj in (self.first_edit, self.second_edit):
            if etype == QEvent.KeyPress:
                key = event.key()
                if key == Qt.Key_Escape:
                    self.cancel_edit()
                    return True
                if key == Qt.Key_Tab and obj is self.first_edit and self.second_edit is not None:
                    self.second_edit.setFocus()
                    self.second_edit.selectAll()
                    return True
            elif etype == QEvent.FocusOut:
                # Defer check so Tab between first_edit and second_edit doesn't close prematurely.
                from PySide6.QtCore import QTimer
                QTimer.singleShot(0, self._check_focus_out)
        return super().eventFilter(obj, event)

    def _check_focus_out(self):
        if not self._editing:
            return
        focus = self.focusWidget()
        if focus in (self.first_edit, self.second_edit):
            return
        self.commit_edit()


class KeywordRow(QFrame):
    """CompactIndexChips-style keyword row: click any tag to remove, click '+' to add inline."""

    changed = Signal()

    def __init__(self, label: str, *, max_items: int = MAX_KEYWORDS, on_change=None, parent=None):
        super().__init__(parent)
        self.setObjectName("KeywordRow")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)

        self.max_items = max_items
        self._on_change = on_change
        self._items: list[str] = []
        self._legacy_disabled_items: list[str] | None = None
        self._editing = False
        self._expanded_overflow = False
        self._active = True
        self._rebuilding = False
        self._app_filter_installed = False
        self._dynamic_widgets: list[QWidget] = []

        root = QHBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(8)

        self.group_label = QLabel(label, self)
        self.group_label.setProperty("role", "kw_group")
        self.group_label.setFixedWidth(72)
        self.group_label.setFixedHeight(24)
        self.group_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        root.addWidget(self.group_label, 0, Qt.AlignTop)

        self.tag_container = QWidget(self)
        self.tag_container.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.tag_layout = FlowLayout(self.tag_container, h_spacing=6, v_spacing=4)
        root.addWidget(self.tag_container, 1)

        # Persistent widgets managed inside tag_layout
        self.empty_label = QLabel("不限", self.tag_container)
        self.empty_label.setProperty("role", "kw_empty")
        self.empty_label.setFixedHeight(24)
        self.empty_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        self.add_hint_btn = QPushButton("+", self.tag_container)
        self.add_hint_btn.setProperty("variant", "index_add")
        self.add_hint_btn.setFixedSize(24, 24)
        self.add_hint_btn.setCursor(Qt.PointingHandCursor)
        self.add_hint_btn.setToolTip("添加关键词")
        self.add_hint_btn.clicked.connect(self.start_edit)

        self.inline_entry = QLineEdit(self.tag_container)
        self.inline_entry.setProperty("role", "kw_input")
        self.inline_entry.setPlaceholderText("输入后回车")
        self.inline_entry.setFixedSize(88, 24)
        self.inline_entry.returnPressed.connect(self._on_enter)
        self.inline_entry.installEventFilter(self)

        self.limit_label = QLabel("已达上限", self.tag_container)
        self.limit_label.setProperty("role", "subtle")
        self.limit_label.setFixedHeight(24)
        self.limit_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        self._render()

    def _install_outside_click_filter(self):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None and not self._app_filter_installed:
            app.installEventFilter(self)
            self._app_filter_installed = True

    def _remove_outside_click_filter(self):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None and self._app_filter_installed:
            app.removeEventFilter(self)
            self._app_filter_installed = False

    def is_editing(self) -> bool:
        return self._editing

    def set_active(self, active: bool):
        self._active = bool(active)
        if not self._active and self._editing:
            self.finish_edit(commit=False)
        self.setEnabled(self._active)
        self._render()

    def load_config_group(self, enabled: bool, keywords: list[str]):
        clean = list(dict.fromkeys(str(k).strip() for k in (keywords or []) if str(k).strip()))
        if enabled:
            self._items = clean
            self._legacy_disabled_items = None
        else:
            self._items = []
            self._legacy_disabled_items = clean if clean else None
        self._editing = False
        self._expanded_overflow = False
        self._remove_outside_click_filter()
        set_widget_property(self, "editing", "false")
        self._render()

    def export_config_group(self) -> tuple[bool, list[str]]:
        if self._items:
            return True, list(self._items)
        if self._legacy_disabled_items:
            return False, list(self._legacy_disabled_items)
        return False, []

    def values(self) -> list[str]:
        return list(self._items)

    def set_values(self, keywords: list[str], *, notify: bool = False):
        self._items = list(dict.fromkeys(str(k).strip() for k in (keywords or []) if str(k).strip()))
        self._legacy_disabled_items = None
        self._expanded_overflow = False
        self._render()
        if notify:
            self._emit_change()

    def add_keyword(self, text: str, *, notify: bool = True) -> bool:
        value = str(text).strip()
        if not value:
            return False
        if len(self._items) >= self.max_items:
            return False
        key = value.casefold()
        if any(item.casefold() == key for item in self._items):
            return False
        self._items.append(value)
        self._legacy_disabled_items = None
        self._render()
        if notify:
            self._emit_change()
        return True

    def remove_keyword(self, value: str, *, notify: bool = True):
        if not self._active:
            return
        key = value.casefold()
        before = len(self._items)
        self._items = [item for item in self._items if item.casefold() != key]
        if len(self._items) != before:
            self._legacy_disabled_items = None
            self._render()
            if notify:
                self._emit_change()
            if self._editing and len(self._items) < self.max_items:
                self.inline_entry.setFocus()

    def commit_entry(self):
        raw = self.inline_entry.text().strip()
        self.inline_entry.clear()
        if raw and len(self._items) < self.max_items:
            self.add_keyword(raw, notify=True)

    def _emit_change(self):
        self.changed.emit()
        if self._on_change is not None:
            self._on_change()

    def start_edit(self):
        if not self._active or self._editing:
            return
        self._editing = True
        self._expanded_overflow = True
        set_widget_property(self, "editing", "true")
        self._render()
        self._install_outside_click_filter()
        if len(self._items) < self.max_items:
            self.inline_entry.setFocus()
        else:
            self.setFocus()

    def finish_edit(self, *, commit: bool = True):
        if not self._editing:
            return
        self._remove_outside_click_filter()
        if commit:
            raw = self.inline_entry.text().strip()
            self.inline_entry.clear()
            if raw and len(self._items) < self.max_items:
                self.add_keyword(raw, notify=True)
        else:
            self.inline_entry.clear()
        self._editing = False
        set_widget_property(self, "editing", "false")
        self._render()

    def _expand_overflow(self):
        self._expanded_overflow = True
        self._render()

    def _on_enter(self):
        raw = self.inline_entry.text().strip()
        self.inline_entry.clear()
        if raw:
            self.add_keyword(raw, notify=True)
        if self._editing and len(self._items) < self.max_items:
            self.inline_entry.setFocus()

    def _clear_layout(self):
        while self.tag_layout.count():
            self.tag_layout.takeAt(0)
        for w in self._dynamic_widgets:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        self._dynamic_widgets = []
        for persistent in (self.empty_label, self.add_hint_btn, self.inline_entry, self.limit_label):
            persistent.hide()

    def _render(self):
        from PySide6.QtCore import QTimer
        self._rebuilding = True
        try:
            self._clear_layout()
            if not self._items and not self._editing:
                self.tag_layout.addWidget(self.empty_label)
                self.empty_label.show()
            else:
                overflow = (not self._editing and not self._expanded_overflow and len(self._items) > self.max_items)
                visible = self._items[: self.max_items - 1] if overflow else self._items
                for item in visible:
                    chip = QPushButton(item, self.tag_container)
                    chip.setProperty("variant", "kw_tag")
                    chip.setFixedHeight(24)
                    chip.setEnabled(self._active)
                    chip.setCursor(Qt.PointingHandCursor if self._active else Qt.ArrowCursor)
                    chip.setToolTip("点击删除")
                    chip.clicked.connect(
                        lambda _=False, v=item: QTimer.singleShot(0, lambda val=v: self.remove_keyword(val))
                    )
                    self.tag_layout.addWidget(chip)
                    chip.show()
                    self._dynamic_widgets.append(chip)
                if overflow:
                    extra = len(self._items) - len(visible)
                    more = QPushButton(f"+{extra}", self.tag_container)
                    more.setProperty("variant", "kw_add")
                    more.setFixedHeight(24)
                    more.setCursor(Qt.PointingHandCursor)
                    more.setToolTip("、".join(self._items))
                    more.clicked.connect(lambda _=False: QTimer.singleShot(0, self._expand_overflow))
                    self.tag_layout.addWidget(more)
                    more.show()
                    self._dynamic_widgets.append(more)

            if self._active:
                if len(self._items) >= self.max_items:
                    if self._editing or self._expanded_overflow:
                        self.tag_layout.addWidget(self.limit_label)
                        self.limit_label.show()
                elif self._editing:
                    self.tag_layout.addWidget(self.inline_entry)
                    self.inline_entry.show()
                else:
                    self.tag_layout.addWidget(self.add_hint_btn)
                    self.add_hint_btn.show()
            self.tag_container.updateGeometry()
            self.updateGeometry()
        finally:
            self._rebuilding = False

    def sizeHint(self):
        hint = super().sizeHint()
        if self.hasHeightForWidth() and self.width() > 0:
            return QSize(hint.width(), self.heightForWidth(self.width()))
        return QSize(hint.width(), 36)

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        if self.hasHeightForWidth() and self.width() > 0:
            return QSize(hint.width(), self.heightForWidth(self.width()))
        return QSize(hint.width(), 36)

    def hideEvent(self, event):
        self._remove_outside_click_filter()
        super().hideEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton and self._active:
            self.start_edit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def eventFilter(self, obj, event):
        etype = event.type()
        if self._editing and not self._rebuilding and etype == QEvent.MouseButtonPress:
            local_pos = self.mapFromGlobal(event.globalPosition().toPoint())
            if not self.rect().contains(local_pos):
                self.finish_edit(commit=True)
                return False
        if obj is self.inline_entry:
            if etype == QEvent.KeyPress and event.key() == Qt.Key_Escape:
                self.finish_edit(commit=False)
                return True
            if etype == QEvent.FocusOut and not self._rebuilding:
                from PySide6.QtCore import QTimer
                QTimer.singleShot(0, self._check_focus_out)
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event: QKeyEvent):
        if self._editing and event.key() == Qt.Key_Escape:
            self.finish_edit(commit=False)
            event.accept()
            return
        super().keyPressEvent(event)

    def _check_focus_out(self):
        if not self._editing or self._rebuilding:
            return
        focus = self.focusWidget()
        if focus is self.inline_entry or (focus is not None and self.isAncestorOf(focus)):
            return
        self.finish_edit(commit=True)
