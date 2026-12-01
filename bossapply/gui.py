"""BossApply desktop UI: CustomTkinter (MIT). Backend is shared on Windows/Linux.
Run from project root: python gui.py
"""
import copy
import os
import queue
import re
import sys
import threading
import tkinter as tk
from tkinter import messagebox

import qrcode
from PIL import Image, ImageDraw

# PyInstaller's windowed executable has no standard streams. Tk libraries and
# task logging still write to them, so provide harmless sinks before imports.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

import customtkinter as ctk

from .app_log import is_logging_enabled, log_file_path, log_info, set_logging_enabled
from .core import (
    CONTROLLER, normalize_config, normalize_delivery_target, read_config, write_config,
)
from .engine.adb_client import AdbClient
from .engine.job_filters import daily_to_monthly_k, monthly_k_to_daily
from .engine.ui_probe import component_status, install_probe, uninstall_probe
from .theme import (
    ACCENT, ACCENT_HOVER, ACCENT_SOFT, ACCENT_SOFT_HOVER, BG, BORDER, DANGER,
    DANGER_SOFT, DANGER_SOFT_HOVER, DANGER_TEXT, ERROR_BORDER, FS_BODY, FS_BRAND,
    FS_CAPTION, FS_INPUT, FS_TITLE, LOG_BG, MUTED, NEUTRAL_BG, NEUTRAL_HOVER,
    SEGMENT_BG, SEGMENT_HOVER, SUCCESS, SUCCESS_SOFT, SUCCESS_TEXT, SURFACE, TEXT,
    WHITE, bind_dynamic_wrap, bind_textbox_scroll, card, danger_button,
    primary_button, secondary_button, section_title, segmented_button,
)

ctk.set_appearance_mode("light")
ctk.set_default_color_theme("blue")
FONT_FAMILY = "Microsoft YaHei UI" if sys.platform == "win32" else "Noto Sans CJK SC"
ctk.ThemeManager.theme["CTkFont"]["family"] = FONT_FAMILY
ctk.ThemeManager.theme["CTkFont"]["size"] = FS_INPUT

DAILY_GOAL = 150
NAV_TABS = ("投递任务", "设置")
EXPECTATIONS_PLACEHOLDER = "例如：Python 后端开发，接受实习，不要销售和外包"
PROBE_ACTIONS = {
    'probe_install': ("安装组件", "正在安装手机组件…", "已安装手机组件", install_probe),
    'probe_uninstall': ("卸载组件", "正在卸载手机组件…", "所选手机已卸载组件", uninstall_probe),
}


class ProgressRing(ctk.CTkFrame):
    """Compact circular progress ring for daily delivery count (full at DAILY_GOAL)."""

    _SIZE = 26
    _SUPERSAMPLE = 4

    def __init__(self, parent, goal=DAILY_GOAL):
        super().__init__(parent, fg_color="#F2F6FF", corner_radius=10, height=36)
        self.goal = goal
        self._count = -1
        self._ring_image = None
        self.ring_label = ctk.CTkLabel(self, text="", width=self._SIZE, height=self._SIZE,
                                       fg_color="transparent")
        self.ring_label.pack(side="left", padx=(10, 6), pady=5)
        self.label = ctk.CTkLabel(self, text="今日投递 0 / 150", text_color=TEXT,
                                  font=ctk.CTkFont(size=13, weight="bold"))
        self.label.pack(side="left", padx=(0, 12), pady=5)
        self.set_count(0)

    def _render_ring(self, ratio, color):
        s = self._SIZE * self._SUPERSAMPLE
        pad = 3 * self._SUPERSAMPLE
        width = 3 * self._SUPERSAMPLE
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        bbox = (pad, pad, s - pad - 1, s - pad - 1)
        draw.ellipse(bbox, outline="#D7E2F5", width=width)
        if ratio is not None:
            if ratio >= 1.0:
                draw.ellipse(bbox, outline=color, width=width)
            elif ratio > 0:
                draw.arc(bbox, start=-90, end=-90 + 360.0 * ratio, fill=color, width=width)
        scale = ctk.ScalingTracker.get_widget_scaling(self) or 1.0
        target = max(self._SIZE, int(round(self._SIZE * scale)))
        if target < s:
            img = img.resize((target, target), Image.LANCZOS)
        return ctk.CTkImage(light_image=img, size=(self._SIZE, self._SIZE))

    def set_count(self, count):
        if count == self._count:
            return
        self._count = count
        if count is None:
            self._ring_image = self._render_ring(None, MUTED)
            self.ring_label.configure(image=self._ring_image)
            self.label.configure(text="今日投递 不可用", text_color=MUTED)
            return
        ratio = max(0.0, min(1.0, count / self.goal))
        color = SUCCESS if count >= self.goal else ACCENT
        self._ring_image = self._render_ring(ratio, color)
        self.ring_label.configure(image=self._ring_image)
        self.label.configure(text=f"今日投递 {count} / {self.goal}", text_color=color if count > 0 else TEXT)

    def cget(self, attribute_name):
        if attribute_name == "text":
            return self.label.cget("text")
        return super().cget(attribute_name)


class TagEditor(ctk.CTkFrame):
    def __init__(self, parent, placeholder, parse_value=str, on_change=None):
        super().__init__(parent, fg_color="transparent")
        self.chips = {}
        self.parse_value = parse_value
        self.on_change = on_change
        self._active = True
        self._last_layout = None

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x")
        self.entry = ctk.CTkEntry(row, width=90, height=32, placeholder_text=placeholder,
                                  border_color=BORDER, fg_color=WHITE, text_color=TEXT)
        self.entry.pack(side="left", fill="x", expand=True, padx=(0, 7))
        self.entry.bind("<Return>", self.add_entry)
        self.add_button = secondary_button(row, text="添加", width=50, height=32, command=self.add_entry)
        self.add_button.pack(side="right")

        self.tag_area = ctk.CTkFrame(self, fg_color="transparent", height=1)
        self.tag_area.pack(fill="x", pady=(4, 0))
        self.tag_area.bind("<Configure>", self._layout_tags)

    def add_entry(self, event=None):
        try:
            self.commit_entry()
        except ValueError as err:
            messagebox.showerror("配置无效", str(err), parent=self.winfo_toplevel())
            return
        if event is not None:
            self.winfo_toplevel().focus_set()

    def commit_entry(self):
        value = self.entry.get().strip()
        if value:
            self.add_tag(self.parse_value(value))
        self.entry.delete(0, "end")

    def add_tag(self, value, *, notify=True):
        key = str(value).casefold()
        if key in self.chips:
            return
        chip = secondary_button(
            self.tag_area, text=f"{value}  ×", height=26, width=10, corner_radius=8,
            font=ctk.CTkFont(size=FS_CAPTION), state="normal" if self._active else "disabled",
            command=lambda k=key: self._remove_tag(k))
        self.chips[key] = (value, chip)
        self._last_layout = None
        self._layout_tags()
        if notify and self.on_change is not None:
            self.on_change()

    def _remove_tag(self, key):
        _, chip = self.chips.pop(key)
        chip.destroy()
        self._last_layout = None
        self._layout_tags()
        if self.on_change is not None:
            self.on_change()

    def values(self):
        return [value for value, _ in self.chips.values()]

    def set_active(self, active):
        self._active = bool(active)
        state = 'normal' if active else 'disabled'
        self.entry.configure(state=state)
        self.add_button.configure(state=state)
        for _, chip in self.chips.values():
            chip.configure(state=state)

    def _layout_tags(self, event=None):
        width = self.tag_area.winfo_width()
        if width <= 1:
            return
        layout_key = (width, tuple(self.chips.keys()))
        if layout_key == self._last_layout:
            return
        self._last_layout = layout_key
        for _, chip in self.chips.values():
            chip.grid_forget()
        if not self.chips:
            self.tag_area.configure(height=1)
            return
        scale = ctk.ScalingTracker.get_widget_scaling(self.tag_area) or 1.0
        gap = int(round(5 * scale))
        row = col = x = 0
        for _, chip in self.chips.values():
            chip_width = chip.winfo_reqwidth()
            if col > 0 and x + chip_width > width:
                row += 1
                col = 0
                x = 0
            chip.grid(row=row, column=col, sticky="w", padx=(0, 5), pady=(0, 5))
            x += chip_width + gap
            col += 1


class KeywordFilter(ctk.CTkFrame):
    def __init__(self, parent, label, on_change=None):
        super().__init__(parent, fg_color="transparent")
        self.enabled = tk.BooleanVar(master=self)
        self.checkbox = ctk.CTkCheckBox(self, text=label, variable=self.enabled, text_color=TEXT, height=24,
                                        checkbox_width=19, checkbox_height=19, fg_color=ACCENT,
                                        command=on_change)
        self.checkbox.pack(anchor="w", pady=(0, 5))
        self.tags = TagEditor(self, "输入关键词", on_change=on_change)
        self.tags.pack(fill="x")


class CompactIndexChips(ctk.CTkFrame):
    """Single-row circular index chips (sorted ascending) with on-demand '+' inline adder."""

    def __init__(self, parent, on_change=None):
        super().__init__(parent, fg_color="transparent", height=30)
        self.on_change = on_change
        self._items = []
        self._chip_buttons = []
        self._adding = False

        self.add_toggle = ctk.CTkButton(
            self, text="+", width=28, height=28, corner_radius=14,
            fg_color=NEUTRAL_BG, hover_color="#E2E8F0", text_color=MUTED,
            font=ctk.CTkFont(size=FS_TITLE, weight="bold"), command=self._open_add)
        self.add_toggle.pack(side="left")

        self.add_box = tk.Frame(self, bg=WHITE, height=28)
        self.add_entry = ctk.CTkEntry(
            self.add_box, width=52, height=28, corner_radius=8,
            border_color=BORDER, fg_color=WHITE, text_color=TEXT, placeholder_text="序号")
        self.add_entry.pack(side="left", padx=(0, 4))
        self.add_entry.bind("<Return>", self._commit_add)
        self.add_entry.bind("<Escape>", lambda _e: self._close_add())
        self.add_ok = primary_button(
            self.add_box, text="✓", width=28, height=28, corner_radius=14,
            command=self._commit_add)
        self.add_ok.pack(side="left")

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
            btn.destroy()
        self._chip_buttons = []
        self.add_toggle.pack_forget()
        self.add_box.pack_forget()
        for val in self._items:
            text = str(val)
            width = 28 if len(text) <= 2 else 28 + (len(text) - 2) * 8
            chip = ctk.CTkButton(
                self, text=text, width=width, height=28, corner_radius=14,
                fg_color="#EAF1FF", hover_color="#FEE2E2", text_color=ACCENT,
                font=ctk.CTkFont(size=12, weight="bold"),
                command=lambda v=val: self._remove(v))
            chip.pack(side="left", padx=(0, 5))
            self._chip_buttons.append(chip)
        if self._adding:
            self.add_box.pack(side="left")
        else:
            self.add_toggle.pack(side="left")

    def _remove(self, val):
        if val in self._items:
            self._items.remove(val)
            self._render()
            if self.on_change is not None:
                self.on_change()

    def _open_add(self):
        if self._adding:
            self._close_add()
            return
        self._adding = True
        self.add_toggle.pack_forget()
        self.add_box.pack(side="left")
        self.add_entry.delete(0, "end")
        self.add_entry.focus_set()

    def _close_add(self):
        self._adding = False
        self.add_box.pack_forget()
        self.add_toggle.pack(side="left")
        self.winfo_toplevel().focus_set()

    def _commit_add(self, event=None):
        raw = self.add_entry.get().strip()
        if not raw:
            self._close_add()
            return
        try:
            added = _parse_photo_indices(raw)
        except ValueError as err:
            messagebox.showerror("配置无效", str(err), parent=self.winfo_toplevel())
            return
        before = list(self._items)
        self._items = sorted(set(self._items) | set(added))
        self._close_add()
        if self._items != before:
            self._render()
            if self.on_change is not None:
                self.on_change()


class CodePinInput(ctk.CTkFrame):
    """6-digit OTP-style segmented code input for WiFi pairing code."""

    def __init__(self, parent, digits=6, on_submit=None):
        super().__init__(parent, fg_color="transparent")
        self.digits = digits
        self.on_submit = on_submit
        self._vars = []
        self._boxes = []
        self._updating = False
        for i in range(digits):
            var = tk.StringVar(master=self)
            box = ctk.CTkEntry(
                self, textvariable=var, width=32, height=34, corner_radius=8,
                justify="center", border_color=BORDER, fg_color=WHITE, text_color=TEXT,
                font=ctk.CTkFont(size=15, weight="bold"))
            box.pack(side="left", padx=(0, 4 if i < digits - 1 else 0))
            var.trace_add("write", lambda *_a, idx=i: self._on_write(idx))
            box.bind("<BackSpace>", lambda e, idx=i: self._on_backspace(idx))
            box.bind("<Return>", self._on_return)
            self._vars.append(var)
            self._boxes.append(box)

    def _on_write(self, idx):
        if self._updating:
            return
        raw = "".join(ch for ch in self._vars[idx].get() if ch.isascii() and ch.isdigit())
        self._updating = True
        try:
            if not raw:
                self._vars[idx].set("")
                return
            for offset, ch in enumerate(raw):
                pos = idx + offset
                if pos >= self.digits:
                    break
                self._vars[pos].set(ch)
            next_idx = min(idx + len(raw), self.digits - 1)
            if idx + len(raw) < self.digits:
                self._boxes[next_idx].focus_set()
        finally:
            self._updating = False

    def _on_backspace(self, idx):
        if not self._vars[idx].get() and idx > 0:
            self._updating = True
            try:
                self._vars[idx - 1].set("")
            finally:
                self._updating = False
            self._boxes[idx - 1].focus_set()
            return "break"
        return None

    def _on_return(self, _event=None):
        self.winfo_toplevel().focus_set()
        if self.on_submit is not None:
            self.on_submit()

    def get(self):
        return "".join(v.get().strip() for v in self._vars)

    def set(self, value):
        digits = "".join(ch for ch in str(value) if ch.isascii() and ch.isdigit())
        self._updating = True
        try:
            for i in range(self.digits):
                self._vars[i].set(digits[i] if i < len(digits) else "")
        finally:
            self._updating = False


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


class Desktop(ctk.CTk):
    def __init__(self, cfg=None):
        cfg = read_config() if cfg is None else normalize_config(cfg)
        super().__init__(fg_color=BG)
        self.title("BossApply")
        self._apply_initial_geometry()
        self.cfg = cfg
        self.events = queue.Queue()
        self.device_choices = {}  # display string -> (serial, port)
        self.device_source = None
        self.device_operation = None
        self.device_cancel = None
        self.closing = False
        self._loading = True
        self._autosave_id = None
        self._status_clear_id = None
        self._qr_refresh_id = None
        self._qr_cancel = None
        self._entry_widgets = {}
        self._invalid_entries = set()
        self._component_status = None  # None | 'missing' | 'outdated' | 'latest'
        self._automatic_reader_device = None
        self._last_log_count = 0
        self._last_logs = []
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
        self._ollama_connected = None  # None | True | False
        self._installed_models = None
        self._expectations_placeholder_active = False
        self._wifi_open = True
        self._init_ui()
        self._load()
        self._loading = False
        state = CONTROLLER.snapshot()
        self._update_controls(state)
        self._update_today_success(state['today_success'])
        self.after(250, self._poll)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._bind_shortcuts()

    def _bind_shortcuts(self):
        def _on_ctrl_enter(_event=None):
            self.start()
            return "break"

        def _on_escape(_event=None):
            if CONTROLLER.snapshot()['running']:
                self.stop()
                return "break"
            return None

        self.bind("<Control-Return>", _on_ctrl_enter)
        self.bind("<Control-KP_Enter>", _on_ctrl_enter)
        self.bind("<Escape>", _on_escape)
        for textbox in (self.expectations_box, self.logs):
            textbox._textbox.bind("<Control-Return>", _on_ctrl_enter)
            textbox._textbox.bind("<Control-KP_Enter>", _on_ctrl_enter)

    def _apply_initial_geometry(self):
        scale = ctk.ScalingTracker.get_window_scaling(self) or 1.0
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        logical_w = screen_w / scale
        logical_h = screen_h / scale
        width = max(480, int(min(860, logical_w * 0.92)))
        height = max(420, int(min(770, logical_h * 0.88)))
        min_w = min(740, width)
        min_h = min(640, height)
        pos_x = max(0, int((screen_w - round(width * scale)) // 2))
        pos_y = max(0, int((screen_h - round(height * scale)) // 2))
        self.minsize(min_w, min_h)
        self.geometry(f"{width}x{height}+{pos_x}+{pos_y}")

    def _card(self, parent):
        return card(parent)

    def _header(self, parent, label):
        section_title(parent, label)

    def _entry(self, parent, label, width=150, show=None, *, autosave=False, expand=True, placeholder=None, on_return=None):
        box = ctk.CTkFrame(parent, fg_color="transparent")
        box.pack(side="left", fill="x" if expand else "none", expand=expand, padx=(0, 10))
        ctk.CTkLabel(box, text=label, text_color=MUTED, font=ctk.CTkFont(size=12)).pack(anchor="w", pady=(0, 3))
        var = tk.StringVar(master=self)
        kwargs = dict(textvariable=var, width=width, height=34, border_color=BORDER,
                      fg_color=WHITE, text_color=TEXT, corner_radius=8,
                      font=ctk.CTkFont(size=14), show=show)
        if placeholder:
            kwargs['placeholder_text'] = placeholder
        entry = ctk.CTkEntry(box, **kwargs)
        entry.pack(fill="x" if expand else "none")
        if autosave:
            var.trace_add("write", lambda *_: self._schedule_autosave())
            entry.bind("<Return>", lambda e: self._blur_and_save())
        elif on_return is not None:
            entry.bind("<Return>", lambda e: (self.focus_set(), on_return()))
        else:
            entry.bind("<Return>", lambda e: self.focus_set())
        return var

    def _inline_entry(self, parent, label, width, suffix=None, *, commit=None, autosave=False, placeholder=None):
        field = ctk.CTkFrame(parent, fg_color="transparent")
        field.pack(side="left", anchor="n", padx=(0, 12))
        if label:
            ctk.CTkLabel(field, text=label, text_color=MUTED).pack(side="left", padx=(0, 6))
        var = tk.StringVar(master=field)
        kwargs = dict(textvariable=var, width=width, height=32, corner_radius=8,
                      border_color=BORDER, fg_color=WHITE, text_color=TEXT)
        if placeholder:
            kwargs['placeholder_text'] = placeholder
        entry = ctk.CTkEntry(field, **kwargs)
        entry.pack(side="left")
        self._entry_widgets[id(var)] = entry
        if commit is not None:
            entry.bind("<FocusOut>", commit)
            entry.bind("<Return>", lambda e: (commit(e), self._blur_and_save()))
        elif autosave:
            entry.bind("<Return>", lambda e: self._blur_and_save())
        else:
            entry.bind("<Return>", lambda e: self.focus_set())
        if autosave:
            var.trace_add("write", lambda *_: self._schedule_autosave())
        if suffix:
            ctk.CTkLabel(field, text=suffix, text_color=MUTED).pack(side="left", padx=(6, 0))
        return var

    def _init_ui(self):
        # --- Unified Top Navigation Bar (custom underline tabs) ---
        topbar = ctk.CTkFrame(self, fg_color=WHITE, corner_radius=0, border_width=0, height=56)
        topbar.pack(fill="x")
        topbar_inner = ctk.CTkFrame(topbar, fg_color="transparent")
        topbar_inner.pack(fill="x", padx=22, pady=(8, 0))
        ctk.CTkLabel(topbar_inner, text="BossApply", font=ctk.CTkFont(size=FS_BRAND, weight="bold"),
                     text_color=TEXT).pack(side="left", padx=(0, 24), pady=(0, 8))

        self.active_tab = tk.StringVar(master=self, value=NAV_TABS[0])
        self._nav_buttons = {}
        self._nav_underlines = {}
        nav_bar = ctk.CTkFrame(topbar_inner, fg_color="transparent")
        nav_bar.pack(side="left")
        for tab_name in NAV_TABS:
            item = ctk.CTkFrame(nav_bar, fg_color="transparent")
            item.pack(side="left", padx=(0, 12))
            btn = ctk.CTkButton(
                item, text=tab_name, height=34, width=76, corner_radius=8,
                fg_color="transparent", hover_color=SURFACE, text_color=MUTED,
                font=ctk.CTkFont(size=FS_INPUT), command=lambda name=tab_name: self._switch_tab(name))
            btn.pack(pady=(0, 6))
            underline = ctk.CTkFrame(item, height=2, corner_radius=1, fg_color="transparent")
            underline.pack(fill="x")
            self._nav_buttons[tab_name] = btn
            self._nav_underlines[tab_name] = underline

        self.today_success = ProgressRing(topbar_inner, goal=DAILY_GOAL)
        self.today_success.pack(side="right", pady=(0, 8))
        self._update_nav_styles()

        ctk.CTkFrame(self, fg_color=BORDER, height=1, corner_radius=0).pack(fill="x")

        # --- Page Container (2 pages: 投递任务 / 设置) ---
        self.page_host = ctk.CTkFrame(self, fg_color="transparent")
        self.page_host.pack(fill="both", expand=True, padx=22, pady=(14, 12))

        self.delivery_page = ctk.CTkScrollableFrame(self.page_host, fg_color="transparent", corner_radius=0)
        self.settings_page = ctk.CTkScrollableFrame(self.page_host, fg_color="transparent", corner_radius=0)
        self._pages = {
            NAV_TABS[0]: self.delivery_page,
            NAV_TABS[1]: self.settings_page,
        }

        self._build_delivery_page(self.delivery_page)
        self._build_settings_page(self.settings_page)
        self.delivery_page.pack(fill="both", expand=True)

    def _update_nav_styles(self):
        current = self.active_tab.get()
        for name, btn in self._nav_buttons.items():
            active = name == current
            btn.configure(
                text_color=ACCENT if active else MUTED,
                font=ctk.CTkFont(size=FS_INPUT, weight="bold" if active else "normal"),
            )
            self._nav_underlines[name].configure(fg_color=ACCENT if active else "transparent")

    def _build_delivery_page(self, content):
        # --- Card 1: 手机设备 ---
        dev = self._card(content)
        dev_row = ctk.CTkFrame(dev, fg_color="transparent")
        dev_row.pack(fill="x", padx=18, pady=12)
        ctk.CTkLabel(dev_row, text="手机设备", text_color=TEXT,
                     font=ctk.CTkFont(size=FS_TITLE, weight="bold")).pack(side="left", padx=(0, 12))
        self.device_menu = ctk.CTkOptionMenu(
            dev_row, values=["请先检测或连接手机"], height=34,
            fg_color=SURFACE, button_color="#E6ECF5", button_hover_color="#D5DDEB",
            text_color=TEXT, dropdown_fg_color=WHITE, dropdown_text_color=TEXT,
            command=self._check_device_component)
        self.device_menu.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.scan_btn = secondary_button(dev_row, text="检测设备", width=96, height=34, command=self.detect)
        self.scan_btn.pack(side="left")

        # --- Card 2: 筛选条件（薪资区间 + 排除关键词） ---
        filter_card = self._card(content)
        self._header(filter_card, "筛选条件")

        salary_row = ctk.CTkFrame(filter_card, fg_color="transparent")
        salary_row.pack(fill="x", padx=18, pady=(0, 10))
        self.salary_rows = (salary_row,)
        ctk.CTkLabel(salary_row, text="薪资", text_color=MUTED).pack(side="left", padx=(0, 8))
        self.salary_min = tk.StringVar(master=self)
        self.salary_max = tk.StringVar(master=self)
        self.salary_unit = tk.StringVar(master=self, value="K/月")
        min_entry = ctk.CTkEntry(salary_row, textvariable=self.salary_min, width=72, height=32,
                                 corner_radius=8, border_color=BORDER, fg_color=WHITE,
                                 text_color=TEXT, placeholder_text="最低")
        min_entry.pack(side="left")
        min_entry.bind("<Return>", lambda _e: self._blur_and_save())
        self._entry_widgets[id(self.salary_min)] = min_entry
        ctk.CTkLabel(salary_row, text="—", text_color=MUTED).pack(side="left", padx=6)
        max_entry = ctk.CTkEntry(salary_row, textvariable=self.salary_max, width=72, height=32,
                                 corner_radius=8, border_color=BORDER, fg_color=WHITE,
                                 text_color=TEXT, placeholder_text="最高")
        max_entry.pack(side="left", padx=(0, 8))
        max_entry.bind("<Return>", lambda _e: self._blur_and_save())
        self._entry_widgets[id(self.salary_max)] = max_entry
        self.salary_min.trace_add("write", lambda *_: self._schedule_autosave())
        self.salary_max.trace_add("write", lambda *_: self._schedule_autosave())

        self.salary_unit_menu = segmented_button(
            salary_row, values=["K/月", "元/天"], variable=self.salary_unit,
            command=self._on_salary_unit_changed, height=30,
            font=ctk.CTkFont(size=FS_CAPTION))
        self.salary_unit_menu.pack(side="left", padx=(0, 14))

        self.allow_negotiable_salary = tk.BooleanVar(master=salary_row)
        ctk.CTkCheckBox(salary_row, text="允许面议", variable=self.allow_negotiable_salary, width=92, height=32,
                        checkbox_width=19, checkbox_height=19, fg_color=ACCENT, text_color=TEXT,
                        command=self._schedule_autosave).pack(side="left")

        ctk.CTkFrame(filter_card, fg_color=BORDER, height=1, corner_radius=0).pack(fill="x", padx=18, pady=(0, 10))

        self.keyword_filters = {}
        exclude_grid = ctk.CTkFrame(filter_card, fg_color="transparent")
        exclude_grid.pack(fill="x", padx=12, pady=(0, 12))
        exclude_grid.grid_columnconfigure((0, 1), weight=1, uniform="exclude_kw")
        for col, (kind, label) in enumerate((("exclude", "排除 · 岗位名称"), ("require_exclude", "排除 · 岗位要求"))):
            editor = KeywordFilter(exclude_grid, label, on_change=self._schedule_autosave)
            editor.grid(row=0, column=col, sticky="new", padx=6)
            self.keyword_filters[kind] = editor

        # --- Card 3: 投递模式 ---
        mode_card = self._card(content)
        mode_top = ctk.CTkFrame(mode_card, fg_color="transparent")
        mode_top.pack(fill="x", padx=18, pady=(14, 10))

        self.ai_enabled = tk.BooleanVar(master=self)
        self.ai_auto_apply = tk.BooleanVar(master=self, value=False)
        self.run_mode = tk.StringVar(master=self, value='普通投递')
        self.mode_menu = segmented_button(
            mode_top, values=['普通投递', 'AI 投递'], variable=self.run_mode,
            command=self._mode_changed, height=34,
            font=ctk.CTkFont(size=FS_INPUT, weight="bold"))
        self.mode_menu.pack(side="left")

        target_box = ctk.CTkFrame(mode_top, fg_color="transparent")
        target_box.pack(side="right")
        self.limit = self._inline_entry(target_box, "目标份数", width=62, suffix="份",
                                        commit=self._commit_target, autosave=True)

        # --- Ordinary Mode Panel (包含关键词) ---
        self.ordinary_panel = ctk.CTkFrame(mode_card, fg_color="transparent")
        include_grid = ctk.CTkFrame(self.ordinary_panel, fg_color="transparent")
        include_grid.pack(fill="x", padx=12, pady=(0, 12))
        include_grid.grid_columnconfigure((0, 1), weight=1, uniform="include_kw")
        for col, (kind, label) in enumerate((("include", "包含 · 岗位名称"), ("require_include", "包含 · 岗位要求"))):
            editor = KeywordFilter(include_grid, label, on_change=self._schedule_autosave)
            editor.grid(row=0, column=col, sticky="new", padx=6)
            self.keyword_filters[kind] = editor

        # --- AI Mode Panel (单行模型状态条 + 岗位预期 + 通过分数) ---
        self.ai_fields = ctk.CTkFrame(mode_card, fg_color="transparent")
        self.analysis_fields = {key: tk.StringVar(master=self) for key in
                                ('base_url', 'model', 'check_limit', 'timeout', 'num_ctx', 'num_predict')}
        self.ai_think = tk.StringVar(master=self, value='关闭')

        self.model_bar = ctk.CTkFrame(self.ai_fields, fg_color=NEUTRAL_BG, corner_radius=9, height=34)
        self.model_bar.pack(fill="x", padx=18, pady=(0, 10))
        self.model_label = ctk.CTkLabel(
            self.model_bar, text="未检测到模型", text_color=MUTED,
            font=ctk.CTkFont(size=FS_BODY, weight="bold"), anchor="w", cursor="hand2")
        self.model_label.pack(fill="x", padx=12, pady=6)
        self.model_bar.bind("<Button-1>", lambda _e: self.open_ai_setup())
        self.model_label.bind("<Button-1>", lambda _e: self.open_ai_setup())

        ctk.CTkLabel(self.ai_fields, text='岗位预期', text_color=TEXT,
                     font=ctk.CTkFont(size=FS_BODY, weight="bold")).pack(anchor='w', padx=18, pady=(0, 4))
        self.expectations_box = ctk.CTkTextbox(self.ai_fields, height=112, wrap='word',
                                               border_width=1, border_color=BORDER,
                                               fg_color=WHITE, text_color=TEXT)
        self.expectations_box.pack(fill='x', padx=18, pady=(0, 10))
        bind_textbox_scroll(self.expectations_box, require_focus=True)
        self.expectations_box._textbox.bind("<FocusIn>", self._on_expectations_focus_in)
        self.expectations_box._textbox.bind("<FocusOut>", self._on_expectations_focus_out)
        self.expectations_box._textbox.bind("<Return>", self._on_expectations_return)
        self.expectations_box._textbox.bind("<Shift-Return>", self._on_expectations_shift_return)
        self.expectations_box.bind("<KeyRelease>", lambda _e: self._schedule_autosave())

        ai_bottom = ctk.CTkFrame(self.ai_fields, fg_color='transparent')
        ai_bottom.pack(fill='x', padx=18, pady=(0, 12))
        self.ai_threshold = self._inline_entry(ai_bottom, '通过分数', width=76, autosave=True)
        self.ai_list_screening = tk.BooleanVar(master=self, value=False)
        self.ai_fast_apply = tk.BooleanVar(master=self, value=False)
        self.list_screen_cb = ctk.CTkCheckBox(
            ai_bottom, text='列表粗筛（不符直接跳过）', variable=self.ai_list_screening,
            text_color=TEXT, checkbox_width=19, checkbox_height=19, fg_color=ACCENT,
            command=self._on_list_screen_toggle)
        self.list_screen_cb.pack(side='left', padx=(6, 12))
        self.fast_apply_cb = ctk.CTkCheckBox(
            ai_bottom, text='明显对口直接投递', variable=self.ai_fast_apply,
            text_color=TEXT, checkbox_width=19, checkbox_height=19, fg_color=ACCENT,
            command=self._schedule_autosave)
        self.fast_apply_cb.pack(side='left')

        # --- Card 4: 发送方式 ---
        send = self._card(content)
        self.send_card = send
        send_top = ctk.CTkFrame(send, fg_color="transparent")
        send_top.pack(fill="x", padx=18, pady=10)
        ctk.CTkLabel(send_top, text="发送方式", text_color=TEXT,
                     font=ctk.CTkFont(size=FS_TITLE, weight="bold")).pack(side="left", padx=(0, 12))
        ctk.CTkLabel(send_top, text="BOSS 默认招呼语", text_color=MUTED,
                     font=ctk.CTkFont(size=FS_BODY)).pack(side="left")
        self.image_enabled = tk.BooleanVar(value=False)
        image_switch = ctk.CTkSwitch(send_top, text="招呼后发送图片", variable=self.image_enabled,
                                     onvalue=True, offvalue=False, progress_color=ACCENT,
                                     text_color=TEXT, command=self._on_image_toggle)
        image_switch.pack(side="right")
        self.image_area = ctk.CTkFrame(send, fg_color="transparent")
        line = ctk.CTkFrame(self.image_area, fg_color="transparent")
        line.pack(fill="x")
        self.album = self._inline_entry(line, "相册", width=130, autosave=True)
        ctk.CTkLabel(line, text="照片序号", text_color=MUTED, height=32).pack(side="left", padx=(0, 6))
        self.photo_indices = CompactIndexChips(line, on_change=self._schedule_autosave)
        self.photo_indices.pack(side="left", fill="x", expand=True)
        self.original = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(line, text="原图发送", variable=self.original, text_color=TEXT, width=88, height=32,
                        checkbox_width=19, checkbox_height=19,
                        command=self._schedule_autosave).pack(side="right")

        # --- Actions + Progress + Live Logs ---
        actions = ctk.CTkFrame(content, fg_color="transparent")
        actions.pack(fill="x", pady=(2, 8))
        self.start_btn = primary_button(actions, text="开始投递", height=42, corner_radius=9,
                                        font=ctk.CTkFont(size=FS_INPUT, weight="bold"), command=self.start)
        self.start_btn.pack(side="left", fill="x", expand=True, padx=(0, 9))
        self.resume_btn = secondary_button(actions, text="继续投递", height=42, corner_radius=9,
                                           command=self.resume)
        self.resume_btn.pack(side="left", fill="x", expand=True, padx=(0, 9))
        self.stop_btn = ctk.CTkButton(actions, text="停止", height=42, width=96, corner_radius=9,
                                      fg_color=NEUTRAL_BG, hover_color=NEUTRAL_HOVER, text_color=TEXT,
                                      command=self.stop)
        self.stop_btn.pack(side="left")

        self.resume_notice = ctk.CTkLabel(content, text='', text_color=MUTED,
                                          wraplength=760, justify='left', anchor='w')
        bind_dynamic_wrap(self.resume_notice, content, pad=24)
        progress = ctk.CTkFrame(content, fg_color="transparent")
        progress.pack(fill="x", pady=(0, 6))
        self.progress_label = ctk.CTkLabel(progress, text="就绪", text_color=MUTED)
        self.progress_label.pack(side="left")
        self.status = ctk.CTkLabel(progress, text="", text_color=MUTED, font=ctk.CTkFont(size=FS_CAPTION))
        self.status.pack(side="left", padx=(12, 0))
        self.progress_count = ctk.CTkLabel(progress, text="本次任务 0 / 0", text_color=MUTED)
        self.progress_count.pack(side="right")
        self.bar = ctk.CTkProgressBar(content, height=7, progress_color=ACCENT, fg_color="#DDE5F2")
        self.bar.pack(fill="x", pady=(0, 10))
        self.bar.set(0)
        self.logs = ctk.CTkTextbox(content, height=110, font=ctk.CTkFont(size=FS_BODY), text_color=TEXT,
                                   fg_color=LOG_BG, corner_radius=9, wrap="word")
        self.logs.pack(fill="x", pady=(0, 8))
        bind_textbox_scroll(self.logs)
        self.logs.configure(state="disabled")

    def _build_settings_page(self, content):
        # --- Card 1 host: AI 模型 (SetupPanel mounted here on demand) ---
        self.setup_host = ctk.CTkFrame(content, fg_color="transparent")
        self.setup_host.pack(fill="x")

        # --- Card 2: WiFi 无线调试（未连设备默认展开，连上设备自动压缩） ---
        wifi_card = self._card(content)
        wifi_top = ctk.CTkFrame(wifi_card, fg_color="transparent")
        wifi_top.pack(fill="x", padx=18, pady=(12, 10))
        ctk.CTkLabel(wifi_top, text="WiFi 无线调试", font=ctk.CTkFont(size=FS_TITLE, weight="bold"),
                     text_color=TEXT).pack(side="left")
        self.wifi_status_badge = ctk.CTkLabel(
            wifi_top, text="未连接", text_color=MUTED, fg_color=NEUTRAL_BG,
            corner_radius=6, height=24, padx=8, font=ctk.CTkFont(size=11))
        self.wifi_status_badge.pack(side="left", padx=(8, 0))
        self.wifi_toggle_btn = ctk.CTkButton(
            wifi_top, text="收起  ▾", height=26, width=72, anchor="e",
            fg_color="transparent", hover_color=SURFACE, text_color=MUTED,
            font=ctk.CTkFont(size=FS_CAPTION), command=self._toggle_wifi_panel)
        self.wifi_toggle_btn.pack(side="right")

        self.wifi_body = ctk.CTkFrame(wifi_card, fg_color="transparent")
        self.wifi_body.pack(fill="x", padx=18, pady=(0, 14))

        # Left column: QR code
        qr_col = ctk.CTkFrame(self.wifi_body, fg_color=BG, corner_radius=10,
                              border_width=1, border_color=BORDER)
        qr_col.pack(side="left", padx=(0, 16), anchor="n")
        self.qr_area = ctk.CTkFrame(qr_col, fg_color="transparent")
        self.qr_image_label = ctk.CTkLabel(self.qr_area, text="", width=144, height=144,
                                           fg_color=WHITE, corner_radius=6)
        self.qr_image_label.pack(pady=(0, 4))
        ctk.CTkLabel(self.qr_area, text="扫码配对", text_color=MUTED,
                     font=ctk.CTkFont(size=FS_CAPTION)).pack()
        self.qr_area.pack(padx=12, pady=(10, 8))

        # Right column: Pairing code & direct IP connect
        manual_col = ctk.CTkFrame(self.wifi_body, fg_color="transparent")
        manual_col.pack(side="left", fill="both", expand=True)

        pair_row = ctk.CTkFrame(manual_col, fg_color="transparent")
        pair_row.pack(fill="x", pady=(0, 10))
        self.pair_address = self._entry(pair_row, "配对地址", width=165, expand=False,
                                        placeholder="192.168.1.5:37215")
        pin_box = ctk.CTkFrame(pair_row, fg_color="transparent")
        pin_box.pack(side="left", padx=(0, 10))
        ctk.CTkLabel(pin_box, text="配对码", text_color=MUTED, font=ctk.CTkFont(size=FS_CAPTION)).pack(anchor="w", pady=(0, 3))
        self.pair_code = CodePinInput(pin_box, digits=6, on_submit=self.pair_wifi)
        self.pair_code.pack(anchor="w")
        self.pair_btn = primary_button(pair_row, text="配对", width=72, height=34, command=self.pair_wifi)
        self.pair_btn.pack(side="left", pady=(19, 0))

        wifi_row = ctk.CTkFrame(manual_col, fg_color="transparent")
        wifi_row.pack(fill="x", pady=(0, 2))
        self.wifi_address = self._entry(wifi_row, "连接地址", width=240, expand=False,
                                        placeholder="192.168.1.5:41234", on_return=self.connect_wifi)
        self.wifi_connect_btn = primary_button(wifi_row, text="连接", width=72, height=34, command=self.connect_wifi)
        self.wifi_connect_btn.pack(side="left", pady=(19, 0))

        # --- Card 3: 连接与控制（合并控制方式 + ADB 参数 + 诊断日志开关） ---
        conn_card = self._card(content)
        self._header(conn_card, "连接与控制")

        ctrl_row = ctk.CTkFrame(conn_card, fg_color="transparent")
        ctrl_row.pack(fill="x", padx=18, pady=(0, 10))
        self.ui_reader = tk.StringVar(master=ctrl_row)
        self.reader_buttons = []
        for value, title in (("command", "ADB 命令"), ("component", "手机组件")):
            button = ctk.CTkRadioButton(ctrl_row, text=title, value=value, variable=self.ui_reader,
                                        height=24, text_color=TEXT, fg_color=ACCENT,
                                        command=self._choose_reader_manually)
            button.pack(side="left", padx=(0, 14))
            self.reader_buttons.append(button)

        self.probe_actions = {}
        for kind, (title, *_) in PROBE_ACTIONS.items():
            control = secondary_button(ctrl_row, text=title, width=82, height=30,
                                       font=ctk.CTkFont(size=FS_CAPTION),
                                       command=lambda action=kind: self._run_probe_action(action))
            control.pack(side="left", padx=(0, 6))
            self.probe_actions[kind] = control
        self.probe_hint = ctk.CTkLabel(ctrl_row, text="未连接", text_color=MUTED, fg_color=NEUTRAL_BG,
                                       corner_radius=6, height=24, padx=8, font=ctk.CTkFont(size=11))
        self.probe_hint.pack(side="left", padx=(4, 0))

        adb_row = ctk.CTkFrame(conn_card, fg_color="transparent")
        adb_row.pack(fill="x", padx=(18, 6), pady=(0, 10))
        self.port = self._entry(adb_row, "端口", width=96, expand=False, autosave=True, placeholder="0 自动")
        self.adb_path = self._entry(adb_row, "路径", autosave=True, placeholder="auto 自动查找")

        log_row = ctk.CTkFrame(conn_card, fg_color="transparent")
        log_row.pack(fill="x", padx=18, pady=(0, 12))
        self.diag_log_enabled = tk.BooleanVar(master=self, value=is_logging_enabled())
        ctk.CTkCheckBox(
            log_row, text="记录诊断日志", variable=self.diag_log_enabled,
            text_color=TEXT, checkbox_width=18, checkbox_height=18, fg_color=ACCENT,
            font=ctk.CTkFont(size=FS_CAPTION), command=self._on_diag_log_toggle).pack(side="left")
        ctk.CTkButton(
            log_row, text="打开日志", height=26, width=72, corner_radius=7,
            fg_color=NEUTRAL_BG, hover_color=NEUTRAL_HOVER, text_color=MUTED,
            font=ctk.CTkFont(size=FS_CAPTION), command=self._open_diag_log).pack(side="left", padx=(10, 0))

    def _set_wifi_expanded(self, expanded):
        self._wifi_open = bool(expanded)
        if self._wifi_open:
            self.wifi_body.pack(fill="x", padx=18, pady=(0, 14))
            self.wifi_toggle_btn.configure(text="收起  ▾")
            self._maybe_start_qr()
        else:
            self.cancel_qr_pairing()
            self.wifi_body.pack_forget()
            self.wifi_toggle_btn.configure(text="展开  ▸")

    def _toggle_wifi_panel(self):
        self._set_wifi_expanded(not self._wifi_open)

    def _on_diag_log_toggle(self):
        enabled = bool(self.diag_log_enabled.get())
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
                messagebox.showerror('无法打开日志', str(exc), parent=self)
        else:
            messagebox.showinfo('诊断日志位置', str(target), parent=self)

    @staticmethod
    def _format_num(value):
        if value is None:
            return ""
        num = float(value)
        return str(int(num)) if num.is_integer() else f"{num:g}"

    def _on_salary_unit_changed(self, new_unit):
        if self._loading:
            return
        convert = monthly_k_to_daily if new_unit == "元/天" else daily_to_monthly_k
        self._loading = True
        try:
            for var in (self.salary_min, self.salary_max):
                raw = var.get().strip()
                if raw:
                    try:
                        val = float(raw)
                        if val > 0:
                            var.set(self._format_num(convert(val)))
                    except ValueError:
                        pass
        finally:
            self._loading = False
        self._schedule_autosave()

    def _on_expectations_focus_in(self, _event=None):
        if self.expectations_box.cget('state') == 'disabled':
            return
        if self._expectations_placeholder_active:
            self._expectations_placeholder_active = False
            self.expectations_box.delete('1.0', 'end')
            self.expectations_box.configure(text_color=TEXT)

    def _on_expectations_focus_out(self, _event=None):
        if self.expectations_box.cget('state') == 'disabled':
            return
        text = self.expectations_box.get('1.0', 'end-1c').strip()
        if not text:
            self._set_expectations_text('')
        self._schedule_autosave()

    def _on_expectations_return(self, _event=None):
        if self.expectations_box.cget('state') == 'disabled':
            return "break"
        self._blur_and_save()
        return "break"

    def _on_expectations_shift_return(self, _event=None):
        if self.expectations_box.cget('state') == 'disabled':
            return "break"
        self.expectations_box._textbox.insert("insert", "\n")
        return "break"

    def _set_expectations_text(self, text):
        prev_state = self.expectations_box.cget('state')
        if prev_state == 'disabled':
            self.expectations_box.configure(state='normal')
        clean = (text or '').strip()
        self.expectations_box.delete('1.0', 'end')
        if clean:
            self._expectations_placeholder_active = False
            self.expectations_box.configure(text_color=TEXT)
            self.expectations_box.insert('1.0', clean)
        else:
            self._expectations_placeholder_active = True
            self.expectations_box.configure(text_color=MUTED)
            self.expectations_box.insert('1.0', EXPECTATIONS_PLACEHOLDER)
        if prev_state == 'disabled':
            self.expectations_box.configure(state='disabled')

    def _get_expectations_text(self):
        if self._expectations_placeholder_active:
            return ''
        return self.expectations_box.get('1.0', 'end-1c').strip()

    def _maybe_start_qr(self):
        if self.closing or self.active_tab.get() != "设置" or not self._wifi_open:
            return
        if self._qr_cancel is None and self.device_operation is None and not CONTROLLER.snapshot()['running']:
            self.start_qr_pairing(silent_error=True)

    def _cancel_qr_refresh(self):
        if self._qr_refresh_id is not None:
            try:
                self.after_cancel(self._qr_refresh_id)
            except tk.TclError:
                pass
            self._qr_refresh_id = None

    def _update_probe_buttons(self):
        install_btn = self.probe_actions['probe_install']
        if self._component_status == 'latest':
            install_btn.configure(text="已是最新", fg_color=NEUTRAL_BG, hover_color=NEUTRAL_BG,
                                  text_color=MUTED, state='disabled')
            self.probe_hint.configure(text="最新", text_color=SUCCESS_TEXT, fg_color=SUCCESS_SOFT)
        elif self._component_status == 'outdated':
            install_btn.configure(text="更新组件", fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color=WHITE)
            self.probe_hint.configure(text="需更新", text_color=ACCENT, fg_color=ACCENT_SOFT)
        elif self._component_status == 'missing':
            install_btn.configure(text="安装组件", fg_color=ACCENT_SOFT, hover_color=ACCENT_SOFT_HOVER, text_color=ACCENT)
            self.probe_hint.configure(text="未安装", text_color=MUTED, fg_color=NEUTRAL_BG)
        else:
            install_btn.configure(text="安装组件", fg_color=ACCENT_SOFT, hover_color=ACCENT_SOFT_HOVER, text_color=ACCENT)
            self.probe_hint.configure(text="未连接", text_color=MUTED, fg_color=NEUTRAL_BG)

    def _on_service_status(self, connected, installed_models):
        self._ollama_connected = connected
        self._installed_models = installed_models
        self._model_label()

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
            for key, variable in self.analysis_fields.items():
                variable.set(str(settings['analysis'][key]))
            self.ai_think.set({False: '关闭', True: '开启', None: '模型默认'}[settings['analysis']['think']])
            self._setup_ready_key = ready_key
            self._model_label()

        self.setup_panel = SetupPanel(
            self.setup_host, cfg, BASE_DIR / 'setup-records',
            CONTROLLER.analysis_runtime, apply,
            on_model_display_change=self._sync_model_label_from_panel,
            on_change=self._schedule_autosave,
            on_service_status=self._on_service_status,
        )
        self.setup_panel.pack(fill="x")
        return self.setup_panel

    def _sync_model_label_from_panel(self):
        if self.setup_panel is not None:
            self.analysis_fields['model'].set(self.setup_panel.fields['model'].get().strip())
        self._model_label()

    def _switch_tab(self, tab_name):
        if tab_name in ("AI 服务与模型", "系统设置"):
            tab_name = "设置"
        if tab_name not in self._pages:
            return
        if tab_name != "设置":
            self.cancel_qr_pairing()
        if tab_name == "设置":
            try:
                panel = self._ensure_setup_panel()
                if not (panel.worker and panel.worker.is_alive()):
                    panel.sync_config(self._make_config())
            except (ValueError, RuntimeError) as exc:
                messagebox.showerror("无法打开设置", str(exc), parent=self)
                self.active_tab.set(NAV_TABS[0])
                tab_name = NAV_TABS[0]
        self.active_tab.set(tab_name)
        self._update_nav_styles()
        for name, page in self._pages.items():
            if name == tab_name:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()
        if tab_name == NAV_TABS[0]:
            self._model_label()
        elif tab_name == "设置":
            if self.setup_panel is not None:
                self.setup_panel.ensure_checked()
            self._maybe_start_qr()

    def _update_today_success(self, count):
        self.today_success.set_count(count)

    def _commit_target(self, event=None):
        self.limit.set(str(normalize_delivery_target(self.limit.get())))
        self._schedule_autosave()

    def _schedule_autosave(self):
        if self._loading or self.closing:
            return
        if self._autosave_id is not None:
            try:
                self.after_cancel(self._autosave_id)
            except tk.TclError:
                pass
        self._autosave_id = self.after(400, self._autosave)

    def _flush_autosave(self):
        if self._autosave_id is not None:
            try:
                self.after_cancel(self._autosave_id)
            except tk.TclError:
                pass
            self._autosave_id = None
        self._autosave()

    def _blur_and_save(self, _event=None):
        self.focus_set()
        self._flush_autosave()

    def _clear_invalid_borders(self):
        for entry in list(self._invalid_entries):
            try:
                entry.configure(border_color=BORDER)
            except tk.TclError:
                pass
        self._invalid_entries.clear()

    def _mark_invalid_fields(self, err):
        self._clear_invalid_borders()
        msg = str(err)
        targets = []
        # Check target limit
        try:
            normalize_delivery_target(self.limit.get())
        except ValueError:
            targets.append(self.limit)
        # Check salary fields
        for var in (self.salary_min, self.salary_max):
            raw = var.get().strip()
            if raw:
                try:
                    val = float(raw)
                    if val <= 0:
                        targets.append(var)
                except ValueError:
                    targets.append(var)
        if not targets and any(word in msg for word in ('薪资', '日薪', '月薪')):
            targets.extend(var for var in (self.salary_min, self.salary_max) if var.get().strip())
        # Check AI pass threshold
        try:
            threshold = float(self.ai_threshold.get())
            if not (0 <= threshold <= 100):
                targets.append(self.ai_threshold)
        except ValueError:
            targets.append(self.ai_threshold)
        if not targets and any(word in msg for word in ('通过分数', '阈值', 'threshold')):
            targets.append(self.ai_threshold)
        if not targets and any(word in msg for word in ('目标', '份数')):
            targets.append(self.limit)
        for var in targets:
            entry = self._entry_widgets.get(id(var))
            if entry is not None:
                entry.configure(border_color=ERROR_BORDER)
                self._invalid_entries.add(entry)

    def _autosave(self):
        self._autosave_id = None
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

    def _load(self):
        self._loading = True
        try:
            c = self.cfg
            self.ui_reader.set(c['device']['ui_reader'])
            for variable, value in (
                (self.limit, c['run']['limit']), (self.album, c['image']['album']),
                (self.port, c['device']['port']),
                (self.adb_path, c['device']['path']),
            ):
                variable.set(str(value))
            min_m, max_m = c['filters'].get('min_monthly_salary_k'), c['filters'].get('max_monthly_salary_k')
            min_d, max_d = c['filters'].get('min_daily_salary'), c['filters'].get('max_daily_salary')
            if min_m is not None or max_m is not None:
                self.salary_unit.set("K/月")
                self.salary_min.set(self._format_num(min_m))
                self.salary_max.set(self._format_num(max_m))
            elif min_d is not None or max_d is not None:
                self.salary_unit.set("元/天")
                self.salary_min.set(self._format_num(min_d))
                self.salary_max.set(self._format_num(max_d))
            else:
                self.salary_unit.set("K/月")
                self.salary_min.set("")
                self.salary_max.set("")
            self.allow_negotiable_salary.set(c['filters']['allow_negotiable_salary'])
            self.image_enabled.set(bool(c['actions']['image']))
            self.original.set(bool(c['image']['original']))
            self.photo_indices.set_values(c['image']['indices'], notify=False)
            self._image_fields_toggle()
            for kind, keyword_filter in self.keyword_filters.items():
                keyword_filter.enabled.set(bool(c['filters'][f'{kind}_enabled']))
                for keyword in c['filters'][f'{kind}_keywords']:
                    keyword_filter.tags.add_tag(keyword, notify=False)
            # Removing the old read-only UI must never silently turn it into sending.
            legacy_analysis = c['ai']['enabled'] and not c['ai']['auto_apply']
            self.ai_enabled.set(c['ai']['enabled'] and not legacy_analysis)
            self.ai_auto_apply.set(c['ai']['auto_apply'] and not legacy_analysis)
            for key, variable in self.analysis_fields.items():
                variable.set(str(c['analysis'][key]))
            self.ai_threshold.set(str(c['ai']['scoring']['pass_threshold']))
            self.ai_list_screening.set(bool(c['ai'].get('list_screening', False)))
            self.ai_fast_apply.set(bool(c['ai'].get('fast_apply_on_clear_match', False)))
            self._sync_fast_apply_state()
            self.ai_think.set({False: '关闭', True: '开启', None: '模型默认'}[c['analysis']['think']])
            self._set_expectations_text(c['ai']['expectations'])
            if self.setup_panel is not None:
                self.setup_panel.load_settings(c)
            self._model_label()
            self._ai_toggle()
            if legacy_analysis:
                self._set_status('旧“只分析”配置已切回普通投递；模型和岗位预期保留，可手动选择 AI 投递。')
        finally:
            self._loading = False

    def _ai_toggle(self):
        enabled = self.ai_enabled.get()
        self.ai_auto_apply.set(enabled)
        self.run_mode.set('AI 投递' if enabled else '普通投递')
        for kind in ('include', 'require_include'):
            editor = self.keyword_filters[kind]
            editor.checkbox.configure(state='disabled' if enabled else 'normal')
            editor.tags.set_active(not enabled)
        if enabled:
            self.ordinary_panel.pack_forget()
            self.ai_fields.pack(fill='x')
        else:
            self.ai_fields.pack_forget()
            self.ordinary_panel.pack(fill='x')
        self.start_btn.configure(text='开始投递')
        self._model_label()

    def _on_list_screen_toggle(self):
        self._sync_fast_apply_state()
        self._schedule_autosave()

    def _sync_fast_apply_state(self):
        enabled = self.ai_list_screening.get()
        if not enabled:
            self.ai_fast_apply.set(False)
        self.fast_apply_cb.configure(state='normal' if enabled else 'disabled')

    def _mode_changed(self, value):
        self.ai_enabled.set(value == 'AI 投递')
        self._ai_toggle()
        self._schedule_autosave()

    def open_analysis_log(self):
        from .core import BASE_DIR
        state = CONTROLLER.snapshot()
        directory = state.get('records_directory') if state.get('mode') in ('analysis', 'ai_delivery') else None
        target = BASE_DIR / 'analysis-records'
        if directory:
            from pathlib import Path
            target = Path(directory)
            readable = target / 'analysis.txt'
            if readable.is_file():
                target = readable
        if not target.exists():
            self._set_status('暂无分析日志；AI 投递运行后会自动记录。')
            return
        if sys.platform == 'win32':
            try:
                os.startfile(str(target))
            except OSError as exc:
                messagebox.showerror('无法打开日志', str(exc), parent=self)
        else:
            messagebox.showinfo('分析日志位置', str(target), parent=self)

    def _model_label(self):
        model = (self.setup_panel.fields['model'].get().strip()
                 if self.setup_panel is not None else self.analysis_fields['model'].get().strip())
        state = CONTROLLER.snapshot()
        running_ai = bool(state.get('running') and state.get('mode') in ('ai_delivery', 'analysis'))
        if not model:
            self.model_bar.configure(fg_color=NEUTRAL_BG)
            self.model_label.configure(text='未检测到模型', text_color=MUTED)
            return
        from .setup.gui import display_model_name
        label = display_model_name(model)
        installed_missing = (
            self._installed_models is not None
            and model not in self._installed_models
            and not any(m == f"{model}:latest" for m in self._installed_models)
        )
        if running_ai:
            self.model_bar.configure(fg_color=SUCCESS_SOFT)
            self.model_label.configure(text=f'{label} · 使用中', text_color=SUCCESS_TEXT)
        elif self._ollama_connected is False or installed_missing:
            self.model_bar.configure(fg_color=NEUTRAL_BG)
            self.model_label.configure(text='未检测到模型', text_color=MUTED)
        else:
            self.model_bar.configure(fg_color=ACCENT_SOFT)
            self.model_label.configure(text=label, text_color=ACCENT)

    def open_ai_setup(self):
        if not self.ai_enabled.get() or self.closing or self.device_operation is not None or CONTROLLER.snapshot()['running']:
            return
        self._switch_tab("设置")

    def _on_image_toggle(self):
        self._image_fields_toggle()
        self._schedule_autosave()

    def _image_fields_toggle(self):
        if self.image_enabled.get():
            self.image_area.pack(fill="x", padx=18, pady=(0, 10))
        else:
            self.image_area.pack_forget()

    def _cancel_status_clear(self):
        if self._status_clear_id is not None:
            try:
                self.after_cancel(self._status_clear_id)
            except tk.TclError:
                pass
            self._status_clear_id = None

    def _set_status(self, text, color=MUTED, *, auto_clear=None):
        self._cancel_status_clear()
        self.status.configure(text=text, text_color=color)
        if auto_clear is None:
            auto_clear = bool(text) and (
                text.startswith("✓") or text == "模型设置已保存" or color == SUCCESS_TEXT
            )
        if auto_clear and not self.closing:
            self._status_clear_id = self.after(3000, self._clear_status)

    def _clear_status(self):
        self._status_clear_id = None
        if not self.closing:
            self.status.configure(text="", text_color=MUTED)

    def _choose_reader_manually(self):
        self._automatic_reader_device = None
        self._schedule_autosave()

    def _apply_detected_reader(self, mode):
        self._automatic_reader_device = self.device_choices.get(self.device_menu.get())
        self.ui_reader.set(mode)

    def _device_config(self):
        cfg = copy.deepcopy(self.cfg['device'])
        cfg['path'] = self.adb_path.get().strip() or 'auto'
        cfg['port'] = self.port.get()
        cfg['serial'] = 'auto'
        return normalize_config({'device': cfg})['device']

    @staticmethod
    def _device_source(cfg):
        return cfg['path'], cfg['port']

    def _selected_device(self, cfg):
        if self.device_source == self._device_source(cfg):
            return self.device_choices.get(self.device_menu.get())
        return None

    def _update_controls(self, state):
        busy = self.closing or self.device_operation is not None or state['running']
        task_busy = self.closing or state['running']
        can_resume = not busy and state['can_resume']
        probe_ready = not busy and self.device_menu.get() in self.device_choices
        controls = (busy, task_busy, self.device_operation, state['running'],
                    state['stopping'], can_resume, probe_ready, self._component_status)
        if controls == self._last_controls:
            return
        self._last_controls = controls
        device_mode = 'disabled' if busy else 'normal'
        task_mode = 'disabled' if task_busy else 'normal'
        self.scan_btn.configure(state=device_mode, text="检测中…" if self.device_operation == 'scan' else "检测设备")
        for control in (self.device_menu, self.pair_btn, self.wifi_connect_btn, self.start_btn):
            control.configure(state=device_mode)
        self.mode_menu.configure(state=task_mode)
        self.expectations_box.configure(state=task_mode)
        self.list_screen_cb.configure(state=task_mode)
        if task_busy:
            self.fast_apply_cb.configure(state='disabled')
        else:
            self._sync_fast_apply_state()
        if self.setup_panel is not None:
            self.setup_panel.set_controls_enabled(not task_busy)
        self._model_label()
        self.resume_btn.configure(state='normal' if can_resume else 'disabled')
        stop_active = state['running'] and not state['stopping']
        if stop_active:
            self.stop_btn.configure(state='normal', fg_color=DANGER_SOFT, hover_color=DANGER_SOFT_HOVER, text_color=DANGER_TEXT)
        else:
            self.stop_btn.configure(state='disabled', fg_color=NEUTRAL_BG, hover_color=NEUTRAL_HOVER, text_color=TEXT)
        for kind, control in self.probe_actions.items():
            if kind == 'probe_install' and self._component_status == 'latest':
                control.configure(state='disabled')
            else:
                control.configure(state='normal' if probe_ready else 'disabled')
        updating_reader = self.device_operation in ('probe_check', *PROBE_ACTIONS)
        for control in self.reader_buttons:
            control.configure(state='disabled' if updating_reader else 'normal')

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

    def _check_device_component(self, _choice=None):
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
            messagebox.showwarning(title, str(err), parent=self)
            return
        selection = self._selected_device(cfg)
        if selection is None:
            messagebox.showwarning(title, "请使用当前 ADB 路径和端口检测或连接手机，再选择设备", parent=self)
            return
        if kind == 'probe_uninstall' and not messagebox.askyesno(
                title, f"从以下手机卸载 BossApply 手机组件？\n\n{self.device_menu.get()}", parent=self):
            return
        cfg['serial'], cfg['port'] = selection

        def job(adb, _cancelled):
            adb.connect()
            action(adb)

        self._start_device_job(kind, cfg, status, job)

    def start_qr_pairing(self, *, silent_error=False):
        self.cancel_qr_pairing()
        if self.closing or self.device_operation is not None or CONTROLLER.snapshot()['running']:
            return
        try:
            cfg = self._device_config()
            name, password, payload = AdbClient.qr_credentials()
            qr = qrcode.QRCode(box_size=10, border=2)
            qr.add_data(payload)
            qr.make(fit=True)
            image = qr.make_image(fill_color="black", back_color="white").convert("RGB")
            scale = ctk.ScalingTracker.get_widget_scaling(self.qr_image_label) or 1.0
            target_px = max(144, int(round(144 * scale)))
            image = image.resize((target_px, target_px), Image.NEAREST)
            qr_image = ctk.CTkImage(light_image=image, size=(144, 144))
        except (ValueError, OSError) as err:
            if not silent_error:
                messagebox.showwarning("扫码配对", str(err), parent=self)
            return

        cancelled = threading.Event()
        source = self._device_source(cfg)
        self._qr_cancel = cancelled
        self.qr_image = qr_image
        self.qr_image_label.configure(image=self.qr_image)

        def run():
            try:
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
        self._cancel_qr_refresh()
        if self._qr_cancel is not None:
            self._qr_cancel.set()
            self._qr_cancel = None

    def _hide_qr(self):
        self.qr_image_label.configure(image=None)
        self.qr_image = None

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
            address = self.pair_address.get().strip()
            code = self.pair_code.get().strip()
            AdbClient._wifi_endpoint(address)
            if len(code) != 6 or not code.isascii() or not code.isdigit():
                raise ValueError("配对码应为手机显示的 6 位数字")
        except ValueError as err:
            messagebox.showwarning("WiFi 配对", str(err), parent=self)
            return

        def job(adb, _cancelled):
            adb.pair_wifi(address, code)
            return self._paired_result(adb, adb.paired_endpoint)

        if self._start_device_job('pair', cfg, "正在 WiFi 配对…", job):
            self.pair_code.set('')

    def connect_wifi(self):
        try:
            cfg = self._device_config()
            address = self.wifi_address.get().strip()
            AdbClient._wifi_endpoint(address)
        except ValueError as err:
            messagebox.showwarning("WiFi 连接", str(err), parent=self)
            return

        def job(adb, _cancelled):
            serial = adb.connect_wifi(address)
            return serial, adb.port, ''

        self._start_device_job('connect', cfg, "正在连接 WiFi 手机…", job)

    def _reader_settings(self):
        return {'device': {'ui_reader': self.ui_reader.get()}}

    def _make_config(self):
        cfg = copy.deepcopy(self.cfg)
        device = self._device_config()
        selection = self._selected_device(device)
        if selection is not None:
            device['serial'] = selection[0]
        elif self._device_source(device) == self._device_source(self.cfg['device']):
            device['serial'] = self.cfg['device']['serial']
        cfg['device'] = device
        cfg['run']['limit'] = self.limit.get()
        for section, values in self._reader_settings().items():
            cfg[section].update(values)
        cfg['actions']['image'] = bool(self.image_enabled.get())
        cfg['actions']['quick_phrase'] = False
        if cfg['actions']['image'] and (not self.ai_enabled.get() or self.ai_auto_apply.get()):
            cfg['image'].update(album=self.album.get().strip() or 'My Documents',
                                indices=self.photo_indices.values(), original=bool(self.original.get()))
        for kind, keyword_filter in self.keyword_filters.items():
            cfg['filters'][f'{kind}_enabled'] = keyword_filter.enabled.get()
            cfg['filters'][f'{kind}_keywords'] = keyword_filter.tags.values()
        unit = self.salary_unit.get()
        raw_min = self.salary_min.get().strip()
        raw_max = self.salary_max.get().strip()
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
        cfg['filters']['allow_negotiable_salary'] = self.allow_negotiable_salary.get()
        cfg['ai']['enabled'] = bool(self.ai_enabled.get())
        cfg['ai']['auto_apply'] = bool(self.ai_auto_apply.get())
        cfg['ai']['expectations'] = self._get_expectations_text()
        cfg['ai']['list_screening'] = bool(self.ai_list_screening.get())
        cfg['ai']['fast_apply_on_clear_match'] = bool(self.ai_list_screening.get() and self.ai_fast_apply.get())
        try:
            cfg['ai']['scoring']['pass_threshold'] = float(self.ai_threshold.get())
        except ValueError as err:
            raise ValueError("通过分数必须是数字") from err
        if self.setup_panel is not None:
            self.setup_panel.export_settings(cfg)
        else:
            for key, variable in self.analysis_fields.items():
                cfg['analysis'][key] = variable.get()
            cfg['analysis']['think'] = {'关闭': False, '开启': True, '模型默认': None}[self.ai_think.get()]
        return normalize_config(cfg)

    def _commit_keyword_entries(self):
        for kind, keyword_filter in self.keyword_filters.items():
            if not (self.ai_enabled.get() and kind in ('include', 'require_include')):
                keyword_filter.tags.commit_entry()

    def save(self, quiet=False):
        try:
            self._commit_keyword_entries()
            cfg = self._make_config()
            self._clear_invalid_borders()
            write_config(cfg)
            self.cfg = cfg
            self._loading = True
            try:
                self.limit.set(str(cfg['run']['limit']))
                if cfg['actions']['image']:
                    self.photo_indices.set_values(cfg['image']['indices'], notify=False)
            finally:
                self._loading = False
            if not quiet:
                self._set_status("✓ 设置已保存", ACCENT)
            return True
        except (ValueError, OSError) as err:
            messagebox.showerror("配置无效", str(err), parent=self)
            return False

    def detect(self):
        try:
            device_cfg = self._device_config()
        except ValueError as err:
            messagebox.showwarning("ADB 检测", str(err), parent=self)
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

    def start(self):
        if self.closing or self.device_operation is not None or CONTROLLER.snapshot()['running']:
            return
        try:
            selection = self._selected_device(self._device_config())
        except ValueError as err:
            messagebox.showerror("配置无效", str(err), parent=self)
            return
        if selection is None:
            messagebox.showwarning("手机设备", "请使用当前 ADB 路径和端口检测或连接手机，再选择设备", parent=self)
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
                    self.update_idletasks()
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
            messagebox.showerror("无法启动投递", str(err), parent=self)
            return
        if started:
            self._set_status("")
            self._last_log_count = 0
            self._last_logs = []
            self._last_result = 'running'
            self.logs.configure(state='normal')
            self.logs.delete('1.0', 'end')
            self.logs.configure(state='disabled')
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
            messagebox.showerror("无法继续投递", str(err), parent=self)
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
        self.device_menu.configure(values=list(devices) or [prompt])
        self.device_menu.set(selected or prompt)
        if devices:
            self.wifi_status_badge.configure(text="已连接", text_color=SUCCESS_TEXT, fg_color=SUCCESS_SOFT)
            if self._wifi_open:
                self._set_wifi_expanded(False)
        else:
            self.wifi_status_badge.configure(text="未连接", text_color=MUTED, fg_color=NEUTRAL_BG)
            self._component_status = None
            self._update_probe_buttons()

    def _handle_device_result(self, kind, source, result, error):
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
                if self.active_tab.get() == "设置" and self._wifi_open:
                    self._qr_refresh_id = self.after(1500, self._maybe_start_qr)
                return
        else:
            cancelled = self.device_cancel.is_set()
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
                self._set_status("已启用手机组件" if usable else "使用 ADB 命令", "#188264")
            self._last_controls = None
            return
        if kind in PROBE_ACTIONS:
            title, _, status, _ = PROBE_ACTIONS[kind]
            if error is None:
                installed = kind == 'probe_install'
                self._component_status = 'latest' if installed else 'missing'
                self._apply_detected_reader('component' if installed else 'command')
                self._update_probe_buttons()
                self._set_status(status, "#188264")
                self._last_controls = None
            else:
                self._set_status(f"{title}失败", "#C24141")
                messagebox.showwarning(title, str(error), parent=self)
            return
        if cancelled:
            return
        if error is not None:
            if kind == 'scan':
                self._show_devices(None, {}, None)
            title = {'scan': "ADB 检测", 'qr': "扫码配对", 'pair': "WiFi 配对", 'connect': "WiFi 连接"}[kind]
            self._set_status(f"{title}失败", "#C24141")
            messagebox.showwarning(title, str(error), parent=self)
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
                self._set_status(f"已检测到 {len(devices)} 台设备", "#188264")
            return

        serial, port, warning = result
        if serial is None:
            self._set_status("已配对，请用主页 IP:端口连接")
            if warning:
                messagebox.showwarning("WiFi 自动连接未完成", warning, parent=self)
            return
        devices = dict(self.device_choices) if self.device_source == source else {}
        device = (serial, port)
        name = next((name for name, choice in devices.items() if choice == device),
                    f"Android · {serial}  (ADB {port})")
        devices[name] = device
        self._show_devices(source, devices, name)
        if not self._check_device_component():
            self._set_status(f"WiFi 已连接 · {serial}", "#188264")

    def _update_logs(self, state):
        log_count = state['log_count']
        if log_count == self._last_log_count:
            return
        logs = state['logs']
        added = min(log_count - self._last_log_count, len(logs)) if log_count >= self._last_log_count else len(logs)
        retained = len(logs) - added
        expired = self._last_logs[:len(self._last_logs) - retained]
        following = self.logs.yview()[1] == 1.0

        self.logs.configure(state='normal')
        if expired:
            if not following:
                self.logs.mark_set('log_view', '@0,0')
                self.logs.mark_gravity('log_view', 'left')
            lines = sum(message.count('\n') + 1 for message in expired)
            self.logs.delete('1.0', f'{lines + 1}.0')
        if added:
            self.logs.insert('end', '\n'.join(logs[retained:]) + '\n')
        if following:
            self.logs.see('end')
        elif expired:
            self.logs.yview('log_view')
            self.logs.mark_unset('log_view')
        self.logs.configure(state='disabled')
        self._last_log_count = log_count
        self._last_logs = logs

    def _poll(self):
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            self._handle_device_result(*event)
            if self.closing or not self.winfo_exists():
                break
        if not self.winfo_exists():
            return
        state = CONTROLLER.snapshot()
        setup_busy = (self.setup_panel is not None and self.setup_panel.worker is not None
                      and self.setup_panel.worker.is_alive())
        if self.closing and not state['running'] and self.device_operation is None and not setup_busy:
            if self.setup_panel is not None:
                self.setup_panel.shutdown()
            self.destroy()
            return
        self._update_controls(state)
        self._update_today_success(state['today_success'])
        if state['can_resume']:
            mode = {'delivery': '普通投递', 'ai_delivery': 'AI 投递', 'analysis': '只分析'}.get(state['mode'], '投递')
            threshold = (state.get('resume_settings') or {}).get('pass_threshold')
            original = mode + (f'，阈值 {threshold:g}' if threshold is not None else '')
            notice = f'暂停任务：{original}。继续沿用原任务设置；修改后请点“开始投递”创建新任务。'
            if notice != self._last_resume_notice:
                self.resume_notice.configure(text=notice)
                self._last_resume_notice = notice
            if not self._last_resume_visible:
                self.resume_notice.pack(fill='x', pady=(0, 8), before=self.progress_label.master)
                self._last_resume_visible = True
        elif self._last_resume_visible:
            self.resume_notice.pack_forget()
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
            self.progress_count.configure(text=text)
            self._last_progress_count = text
        resume_text = '继续只分析' if analysis else '继续投递'
        if resume_text != self._last_resume_btn_text:
            self.resume_btn.configure(text=resume_text)
            self._last_resume_btn_text = resume_text
        bar_value = n / limit if limit else 0
        if bar_value != self._last_bar_value:
            self.bar.set(bar_value)
            self._last_bar_value = bar_value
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
                if self.setup_panel is not None and self.ai_enabled.get():
                    self.setup_panel.ensure_checked()
        if progress_text != self._last_progress_label:
            self.progress_label.configure(text=progress_text)
            self._last_progress_label = progress_text
        self._last_result = state['result']
        self._update_logs(state)
        self.after(350, self._poll)

    def _close(self):
        self.closing = True
        self.cancel_qr_pairing()
        self._cancel_status_clear()
        if self._autosave_id is not None:
            try:
                self.after_cancel(self._autosave_id)
            except tk.TclError:
                pass
            self._autosave_id = None
        if self.setup_panel is not None:
            self.setup_panel.cancel()
        CONTROLLER.halt()
        changing_probe = self.device_operation in PROBE_ACTIONS
        if self.device_cancel is not None and not changing_probe:
            self.device_cancel.set()
        state = CONTROLLER.snapshot()
        setup_busy = (self.setup_panel is not None and self.setup_panel.worker is not None
                      and self.setup_panel.worker.is_alive())
        if state['running'] or self.device_operation is not None or setup_busy:
            self._update_controls(state)
            self._set_status("等待组件操作完成后关闭…" if changing_probe else "正在停止操作并关闭…")
        else:
            if self.setup_panel is not None:
                self.setup_panel.shutdown()
            self.destroy()


def main():
    try:
        cfg = read_config()
    except (OSError, ValueError) as err:
        dialog = tk.Tk()
        dialog.withdraw()
        try:
            messagebox.showerror("无法读取设置", str(err), parent=dialog)
        finally:
            dialog.destroy()
        return
    Desktop(cfg).mainloop()


if __name__ == '__main__':
    main()
