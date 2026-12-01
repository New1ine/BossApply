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
from PIL import ImageTk

# PyInstaller's windowed executable has no standard streams. Tk libraries and
# task logging still write to them, so provide harmless sinks before imports.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

import customtkinter as ctk

from .core import (
    CONTROLLER, normalize_config, normalize_delivery_target, read_config, write_config,
)
from .engine.adb_client import AdbClient
from .engine.ui_probe import component_status, install_probe, uninstall_probe

ctk.set_appearance_mode("light")
ctk.set_default_color_theme("blue")
FONT_FAMILY = "Microsoft YaHei UI" if sys.platform == "win32" else "Noto Sans CJK SC"
ctk.ThemeManager.theme["CTkFont"]["family"] = FONT_FAMILY
ctk.ThemeManager.theme["CTkFont"]["size"] = 14

BG = "#F5F7FB"
WHITE = "#FFFFFF"
TEXT = "#162033"
MUTED = "#4B5563"
ACCENT = "#2563EB"
SUCCESS = "#16A34A"
BORDER = "#E5E9F0"
DAILY_GOAL = 150
NAV_TABS = ("投递任务", "AI 服务与模型", "系统设置")
PROBE_ACTIONS = {
    'probe_install': ("安装组件", "正在安装手机组件…", "已安装手机组件", install_probe),
    'probe_uninstall': ("卸载组件", "正在卸载手机组件…", "所选手机已卸载组件", uninstall_probe),
}


class ProgressRing(ctk.CTkFrame):
    """Compact circular progress ring for daily delivery count (full at DAILY_GOAL)."""

    def __init__(self, parent, goal=DAILY_GOAL):
        super().__init__(parent, fg_color="#F2F6FF", corner_radius=10, height=36)
        self.goal = goal
        self._count = -1
        self.canvas = tk.Canvas(self, width=26, height=26, bg="#F2F6FF",
                                highlightthickness=0, borderwidth=0)
        self.canvas.pack(side="left", padx=(10, 6), pady=5)
        self.label = ctk.CTkLabel(self, text="今日投递 0 / 150", text_color=TEXT,
                                  font=ctk.CTkFont(size=13, weight="bold"))
        self.label.pack(side="left", padx=(0, 12), pady=5)
        self.set_count(0)

    def set_count(self, count):
        if count == self._count:
            return
        self._count = count
        self.canvas.delete("all")
        # Track ring
        self.canvas.create_oval(3, 3, 23, 23, outline="#D7E2F5", width=3)
        if count is None:
            self.label.configure(text="今日投递 不可用", text_color=MUTED)
            return
        ratio = max(0.0, min(1.0, count / self.goal))
        color = SUCCESS if count >= self.goal else ACCENT
        if ratio >= 1.0:
            self.canvas.create_oval(3, 3, 23, 23, outline=color, width=3)
        elif ratio > 0:
            extent = -360.0 * ratio
            self.canvas.create_arc(3, 3, 23, 23, start=90, extent=extent,
                                   style="arc", outline=color, width=3)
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

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x")
        self.entry = ctk.CTkEntry(row, width=90, height=32, placeholder_text=placeholder,
                                  border_color=BORDER, fg_color=WHITE, text_color=TEXT)
        self.entry.pack(side="left", fill="x", expand=True, padx=(0, 7))
        self.entry.bind("<Return>", self.add_entry)
        self.add_button = ctk.CTkButton(row, text="添加", width=50, height=32, fg_color="#EAF1FF",
                                        hover_color="#D9E7FF", text_color=ACCENT,
                                        command=self.add_entry)
        self.add_button.pack(side="right")

        self.tag_area = tk.Frame(self, bg=WHITE, height=1)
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
        chip = tk.Button(self.tag_area, text=f"{value}  ×", font=(FONT_FAMILY, 10),
                         bg="#EAF1FF", activebackground="#D9E7FF", fg=ACCENT,
                         activeforeground=ACCENT, relief="flat", borderwidth=0,
                         highlightthickness=0, padx=8, pady=3, cursor="hand2",
                         command=lambda: self._remove_tag(key))
        self.chips[key] = (value, chip)
        self._layout_tags()
        if notify and self.on_change is not None:
            self.on_change()

    def _remove_tag(self, key):
        _, chip = self.chips.pop(key)
        chip.destroy()
        self._layout_tags()
        if self.on_change is not None:
            self.on_change()

    def values(self):
        return [value for value, _ in self.chips.values()]

    def set_active(self, active):
        state = 'normal' if active else 'disabled'
        self.entry.configure(state=state)
        self.add_button.configure(state=state)
        for _, chip in self.chips.values():
            chip.configure(state=state)

    def _layout_tags(self, event=None):
        width = self.tag_area.winfo_width()
        if width <= 1:
            return
        x = y = row_height = 0
        for _, chip in self.chips.values():
            chip.configure(wraplength=max(1, width - 20))
            chip_width = min(chip.winfo_reqwidth(), width)
            chip_height = chip.winfo_reqheight()
            if x and x + chip_width > width:
                x, y, row_height = 0, y + row_height + 5, 0
            chip.place(x=x, y=y, width=chip_width)
            x += chip_width + 5
            row_height = max(row_height, chip_height)
        self.tag_area.configure(height=max(1, y + row_height))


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
            fg_color="#EAF1FF", hover_color="#D9E7FF", text_color=ACCENT,
            font=ctk.CTkFont(size=15, weight="bold"), command=self._open_add)
        self.add_toggle.pack(side="left")

        self.add_box = tk.Frame(self, bg=WHITE, height=28)
        self.add_entry = ctk.CTkEntry(
            self.add_box, width=52, height=28, corner_radius=8,
            border_color=BORDER, fg_color=WHITE, text_color=TEXT, placeholder_text="序号")
        self.add_entry.pack(side="left", padx=(0, 4))
        self.add_entry.bind("<Return>", self._commit_add)
        self.add_entry.bind("<Escape>", lambda _e: self._close_add())
        self.add_ok = ctk.CTkButton(
            self.add_box, text="✓", width=28, height=28, corner_radius=14,
            fg_color=ACCENT, hover_color="#1D4ED8", text_color=WHITE,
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
        self.geometry("860x770")
        self.minsize(740, 640)
        self.cfg = cfg
        self.events = queue.Queue()
        self.device_choices = {}  # display string -> (serial, port)
        self.device_source = None
        self.device_operation = None
        self.device_cancel = None
        self.closing = False
        self._loading = True
        self._autosave_id = None
        self._qr_refresh_id = None
        self._qr_cancel = None
        self._component_status = None  # None | 'missing' | 'outdated' | 'latest'
        self._automatic_reader_device = None
        self._last_log_count = 0
        self._last_logs = []
        self._last_result = "idle"
        self._last_controls = None
        self.setup_panel = None
        self._setup_ready_key = None
        self._init_ui()
        self._load()
        self._loading = False
        state = CONTROLLER.snapshot()
        self._update_controls(state)
        self._update_today_success(state['today_success'])
        self.after(250, self._poll)
        self.protocol("WM_DELETE_WINDOW", self._close)

    def _card(self, parent):
        frame = ctk.CTkFrame(parent, fg_color=WHITE, corner_radius=14, border_width=1, border_color=BORDER)
        frame.pack(fill="x", pady=(0, 12))
        return frame

    def _header(self, parent, label):
        ctk.CTkLabel(parent, text=label, font=ctk.CTkFont(size=15, weight="bold"),
                     text_color=TEXT).pack(anchor="w", padx=18, pady=(14, 8))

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
        # --- Unified Top Navigation Bar ---
        topbar = ctk.CTkFrame(self, fg_color=WHITE, corner_radius=0, border_width=0, height=58)
        topbar.pack(fill="x")
        topbar_inner = ctk.CTkFrame(topbar, fg_color="transparent")
        topbar_inner.pack(fill="x", padx=22, pady=10)
        ctk.CTkLabel(topbar_inner, text="BossApply", font=ctk.CTkFont(size=17, weight="bold"),
                     text_color=TEXT).pack(side="left", padx=(0, 18))

        self.active_tab = tk.StringVar(master=self, value=NAV_TABS[0])
        self.nav_menu = ctk.CTkSegmentedButton(
            topbar_inner, values=list(NAV_TABS), variable=self.active_tab,
            command=self._switch_tab, height=34,
            fg_color="#EEF2F8", unselected_color="#EEF2F8", unselected_hover_color="#E2E9F5",
            selected_color=ACCENT, selected_hover_color="#1D4ED8",
            text_color=TEXT, text_color_disabled=MUTED)
        self.nav_menu.pack(side="left")

        self.today_success = ProgressRing(topbar_inner, goal=DAILY_GOAL)
        self.today_success.pack(side="right")

        ctk.CTkFrame(self, fg_color=BORDER, height=1, corner_radius=0).pack(fill="x")

        # --- Page Container ---
        self.page_host = ctk.CTkFrame(self, fg_color="transparent")
        self.page_host.pack(fill="both", expand=True, padx=22, pady=(14, 12))

        self.delivery_page = ctk.CTkScrollableFrame(self.page_host, fg_color="transparent", corner_radius=0)
        self.ai_service_page = ctk.CTkScrollableFrame(self.page_host, fg_color="transparent", corner_radius=0)
        self.system_page = ctk.CTkScrollableFrame(self.page_host, fg_color="transparent", corner_radius=0)
        self._pages = {
            NAV_TABS[0]: self.delivery_page,
            NAV_TABS[1]: self.ai_service_page,
            NAV_TABS[2]: self.system_page,
        }

        self._build_delivery_page(self.delivery_page)
        self._build_system_page(self.system_page)
        self.delivery_page.pack(fill="both", expand=True)

    def _build_delivery_page(self, content):
        # --- Card 1: 手机设备（精简一行，无多余按钮与状态区） ---
        dev = self._card(content)
        dev_row = ctk.CTkFrame(dev, fg_color="transparent")
        dev_row.pack(fill="x", padx=18, pady=12)
        ctk.CTkLabel(dev_row, text="手机设备", text_color=TEXT,
                     font=ctk.CTkFont(size=15, weight="bold")).pack(side="left", padx=(0, 12))
        self.device_menu = ctk.CTkOptionMenu(
            dev_row, values=["请先检测或连接手机"], height=34,
            fg_color="#F2F5FA", button_color="#E6ECF5", button_hover_color="#D5DDEB",
            text_color=TEXT, dropdown_fg_color=WHITE, dropdown_text_color=TEXT,
            command=self._check_device_component)
        self.device_menu.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.scan_btn = ctk.CTkButton(dev_row, text="检测设备", width=96, height=34,
                                      fg_color="#EAF1FF", hover_color="#D9E7FF", text_color=ACCENT,
                                      command=self.detect)
        self.scan_btn.pack(side="left")

        # --- Card 2: 运行模式与筛选规则（模式与薪资同处上层） ---
        mode_card = self._card(content)
        mode_top = ctk.CTkFrame(mode_card, fg_color="transparent")
        mode_top.pack(fill="x", padx=18, pady=(14, 10))

        self.ai_enabled = tk.BooleanVar(master=self)
        self.ai_auto_apply = tk.BooleanVar(master=self, value=False)
        self.run_mode = tk.StringVar(master=self, value='普通投递')
        self.mode_menu = ctk.CTkSegmentedButton(
            mode_top, values=['普通投递', 'AI 投递'], variable=self.run_mode,
            command=self._mode_changed, height=36, width=260,
            fg_color="#EEF2F8", unselected_color="#EEF2F8", unselected_hover_color="#E2E9F5",
            selected_color=ACCENT, selected_hover_color="#1D4ED8",
            text_color=TEXT, font=ctk.CTkFont(size=14, weight="bold"))
        self.mode_menu.pack(side="left")

        target_box = ctk.CTkFrame(mode_top, fg_color="transparent")
        target_box.pack(side="right")
        self.limit = self._inline_entry(target_box, "目标份数", width=62, suffix="份",
                                        commit=self._commit_target, autosave=True)

        # --- 公共上层：薪资筛选（先筛薪资，再按模式做关键词或 AI 筛选） ---
        min_salary = ctk.CTkFrame(mode_card, fg_color="transparent")
        min_salary.pack(fill="x", padx=18, pady=(0, 4))
        max_salary = ctk.CTkFrame(mode_card, fg_color="transparent")
        max_salary.pack(fill="x", padx=18, pady=(0, 8))
        self.salary_rows = (min_salary, max_salary)
        self.salary_fields = {
            'min_daily_salary': self._inline_entry(min_salary, "最低薪资", width=66, suffix="元/天", autosave=True),
            'min_monthly_salary_k': self._inline_entry(min_salary, None, width=66, suffix="K", autosave=True),
            'max_daily_salary': self._inline_entry(max_salary, "最高薪资", width=66, suffix="元/天", autosave=True),
            'max_monthly_salary_k': self._inline_entry(max_salary, None, width=66, suffix="K", autosave=True),
        }
        self.allow_negotiable_salary = tk.BooleanVar(master=min_salary)
        ctk.CTkCheckBox(min_salary, text="允许面议", variable=self.allow_negotiable_salary, width=92, height=32,
                        checkbox_width=19, checkbox_height=19, fg_color=ACCENT, text_color=TEXT,
                        command=self._schedule_autosave).pack(side="left")
        ctk.CTkLabel(min_salary, text="先按薪资初筛，再进入下方模式", text_color=MUTED,
                     font=ctk.CTkFont(size=12)).pack(side="right")

        ctk.CTkFrame(mode_card, fg_color=BORDER, height=1, corner_radius=0).pack(fill="x", padx=18, pady=(0, 10))

        # --- Ordinary Mode Panel (关键词筛选) ---
        self.ordinary_panel = ctk.CTkFrame(mode_card, fg_color="transparent")
        filters = ctk.CTkTabview(self.ordinary_panel, height=122, anchor="nw", fg_color="transparent",
                                 segmented_button_fg_color="#F2F5FA",
                                 segmented_button_unselected_color="#F2F5FA",
                                 segmented_button_unselected_hover_color="#EBF0F9",
                                 segmented_button_selected_color="#DAE7FF",
                                 segmented_button_selected_hover_color="#D0E1FC", text_color=TEXT)
        filters.pack(fill="x", padx=14, pady=(0, 10))
        self.keyword_tabs = filters
        self.keyword_filters = {}
        for prefix, label in (("", "岗位名称关键词"), ("require_", "岗位要求关键词")):
            tab = filters.add(label)
            tab.grid_columnconfigure((0, 1), weight=1, uniform="filters")
            for column, (kind, text) in enumerate((("exclude", "排除关键词"), ("include", "包含关键词"))):
                editor = KeywordFilter(tab, text, on_change=self._schedule_autosave)
                editor.grid(row=0, column=column, sticky="new", padx=(6, 6), pady=(2, 0))
                self.keyword_filters[prefix + kind] = editor

        # --- AI Mode Panel (简洁：模型状态条 + 岗位预期 + 通过分数) ---
        self.ai_fields = ctk.CTkFrame(mode_card, fg_color="transparent")
        self.analysis_fields = {key: tk.StringVar(master=self) for key in
                                ('base_url', 'model', 'check_limit', 'timeout', 'num_ctx', 'num_predict')}
        self.ai_think = tk.StringVar(master=self, value='关闭')

        model_bar = ctk.CTkFrame(self.ai_fields, fg_color="#F5F7FB", corner_radius=10,
                                 border_width=1, border_color=BORDER)
        model_bar.pack(fill="x", padx=18, pady=(0, 10))
        model_bar_inner = ctk.CTkFrame(model_bar, fg_color="transparent")
        model_bar_inner.pack(fill="x", padx=12, pady=8)
        self.model_label = ctk.CTkLabel(model_bar_inner, text='', text_color=TEXT,
                                        font=ctk.CTkFont(size=13), anchor='w')
        self.model_label.pack(side="left", fill="x", expand=True)
        self.setup_button = ctk.CTkButton(model_bar_inner, text='管理模型与服务', height=30, width=124,
                                          corner_radius=8, fg_color=ACCENT, hover_color="#1D4ED8",
                                          command=self.open_ai_setup)
        self.setup_button.pack(side="left", padx=(8, 6))
        self.analysis_log_button = ctk.CTkButton(model_bar_inner, text='分析日志', height=30, width=82,
                                                 corner_radius=8, fg_color="#EAF1FF", hover_color="#D9E7FF",
                                                 text_color=ACCENT, command=self.open_analysis_log)
        self.analysis_log_button.pack(side="left")

        ctk.CTkLabel(self.ai_fields, text='岗位预期（描述目标岗位方向、必须满足的条件和希望避开的类型）',
                     text_color=TEXT, font=ctk.CTkFont(size=13, weight="bold")).pack(anchor='w', padx=18, pady=(0, 4))
        self.expectations_box = ctk.CTkTextbox(self.ai_fields, height=118, wrap='word',
                                               border_width=1, border_color=BORDER,
                                               fg_color=WHITE, text_color=TEXT)
        self.expectations_box.pack(fill='x', padx=18, pady=(0, 10))
        self.expectations_box.bind("<KeyRelease>", lambda _e: self._schedule_autosave())
        self.expectations_box.bind("<FocusOut>", lambda _e: self._schedule_autosave())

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
        self.ai_notice = ctk.CTkLabel(ai_bottom, text='', text_color=MUTED, font=ctk.CTkFont(size=12))

        # --- Card 3: 发送方式（单行紧凑排版，去掉空白大框） ---
        send = self._card(content)
        self.send_card = send
        send_top = ctk.CTkFrame(send, fg_color="transparent")
        send_top.pack(fill="x", padx=18, pady=10)
        ctk.CTkLabel(send_top, text="发送方式", text_color=TEXT,
                     font=ctk.CTkFont(size=15, weight="bold")).pack(side="left", padx=(0, 12))
        ctk.CTkLabel(send_top, text="BOSS 默认招呼语", text_color=MUTED,
                     font=ctk.CTkFont(size=13)).pack(side="left")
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
        ctk.CTkLabel(self.image_area, text="点击 + 添加序号，点击标签可移除；按相册从左到右、从上到下编号。",
                     text_color=MUTED, font=ctk.CTkFont(size=12)).pack(anchor="w", pady=(4, 0))

        # --- Actions + Progress + Live Logs ---
        actions = ctk.CTkFrame(content, fg_color="transparent")
        actions.pack(fill="x", pady=(2, 8))
        self.start_btn = ctk.CTkButton(actions, text="开始投递", height=42, corner_radius=9,
                                       fg_color=ACCENT, hover_color="#1D4ED8",
                                       font=ctk.CTkFont(size=14, weight="bold"), command=self.start)
        self.start_btn.pack(side="left", fill="x", expand=True, padx=(0, 9))
        self.resume_btn = ctk.CTkButton(actions, text="继续投递", height=42, corner_radius=9,
                                        fg_color="#EAF1FF", hover_color="#D9E7FF", text_color=ACCENT,
                                        command=self.resume)
        self.resume_btn.pack(side="left", fill="x", expand=True, padx=(0, 9))
        self.stop_btn = ctk.CTkButton(actions, text="停止", height=42, width=96, corner_radius=9,
                                      fg_color="#F0F2F6", hover_color="#E1E6EF", text_color=TEXT,
                                      command=self.stop)
        self.stop_btn.pack(side="left")

        self.resume_notice = ctk.CTkLabel(content, text='', text_color=MUTED,
                                          wraplength=760, justify='left', anchor='w')
        progress = ctk.CTkFrame(content, fg_color="transparent")
        progress.pack(fill="x", pady=(0, 6))
        self.progress_label = ctk.CTkLabel(progress, text="就绪", text_color=MUTED)
        self.progress_label.pack(side="left")
        self.status = ctk.CTkLabel(progress, text="", text_color=MUTED, font=ctk.CTkFont(size=12))
        self.status.pack(side="left", padx=(12, 0))
        self.progress_count = ctk.CTkLabel(progress, text="本次任务 0 / 0", text_color=MUTED)
        self.progress_count.pack(side="right")
        self.bar = ctk.CTkProgressBar(content, height=7, progress_color=ACCENT, fg_color="#DDE5F2")
        self.bar.pack(fill="x", pady=(0, 10))
        self.bar.set(0)
        self.logs = ctk.CTkTextbox(content, height=110, font=ctk.CTkFont(size=13), text_color=TEXT,
                                   fg_color="#EDF2F8", corner_radius=9, wrap="word")
        self.logs.pack(fill="x", pady=(0, 8))
        self.logs.configure(state="disabled")

    def _build_system_page(self, content):
        # --- Card A: WiFi 无线调试（左：扫码二维码自动刷新；右：配对码与主页连接，一栏并列） ---
        wifi_card = self._card(content)
        wifi_top = ctk.CTkFrame(wifi_card, fg_color="transparent")
        wifi_top.pack(fill="x", padx=18, pady=(14, 8))
        ctk.CTkLabel(wifi_top, text="WiFi 无线调试", font=ctk.CTkFont(size=15, weight="bold"),
                     text_color=TEXT).pack(side="left")
        ctk.CTkLabel(wifi_top, text="安卓 11+ 同 WiFi 开启无线调试，扫码或输入配对码任选其一",
                     font=ctk.CTkFont(size=12), text_color=MUTED).pack(side="right")

        wifi_body = ctk.CTkFrame(wifi_card, fg_color="transparent")
        wifi_body.pack(fill="x", padx=18, pady=(0, 14))

        # Left column: QR code (always displayed & auto-refreshed when on 系统设置)
        qr_col = ctk.CTkFrame(wifi_body, fg_color="#F5F7FB", corner_radius=10,
                              border_width=1, border_color=BORDER, width=168, height=168)
        qr_col.pack(side="left", padx=(0, 16), anchor="n")
        qr_col.pack_propagate(False)
        self.qr_area = ctk.CTkFrame(qr_col, fg_color="transparent")
        self.qr_image_label = tk.Label(self.qr_area, bg="white", borderwidth=0)
        self.qr_image_label.pack(pady=(8, 4))
        ctk.CTkLabel(self.qr_area, text="扫码配对", text_color=MUTED,
                     font=ctk.CTkFont(size=12)).pack()
        self.qr_area.pack(expand=True)

        # Right column: Pairing code & direct IP connect
        manual_col = ctk.CTkFrame(wifi_body, fg_color="transparent")
        manual_col.pack(side="left", fill="both", expand=True)

        pair_row = ctk.CTkFrame(manual_col, fg_color="transparent")
        pair_row.pack(fill="x", pady=(0, 10))
        self.pair_address = self._entry(pair_row, "配对弹窗 IP:端口", width=165, expand=False,
                                        placeholder="192.168.1.5:37215")
        pin_box = ctk.CTkFrame(pair_row, fg_color="transparent")
        pin_box.pack(side="left", padx=(0, 10))
        ctk.CTkLabel(pin_box, text="6 位配对码", text_color=MUTED, font=ctk.CTkFont(size=12)).pack(anchor="w", pady=(0, 3))
        self.pair_code = CodePinInput(pin_box, digits=6, on_submit=self.pair_wifi)
        self.pair_code.pack(anchor="w")
        self.pair_btn = ctk.CTkButton(pair_row, text="开始配对", width=84, height=34,
                                      command=self.pair_wifi)
        self.pair_btn.pack(side="left", pady=(19, 0))

        wifi_row = ctk.CTkFrame(manual_col, fg_color="transparent")
        wifi_row.pack(fill="x", pady=(0, 2))
        self.wifi_address = self._entry(wifi_row, "主页 IP:端口（自动连接失败时填写）",
                                        width=240, expand=False, placeholder="192.168.1.5:41234",
                                        on_return=self.connect_wifi)
        self.wifi_connect_btn = ctk.CTkButton(wifi_row, text="连接手机", width=84, height=34,
                                              command=self.connect_wifi)
        self.wifi_connect_btn.pack(side="left", pady=(19, 0))

        # --- Card B: 控制方式（四字状态：安装组件 / 更新组件 / 已是最新） ---
        reader_card = self._card(content)
        self._header(reader_card, "控制方式")
        readers = ctk.CTkFrame(reader_card, fg_color="transparent")
        readers.pack(fill="x", padx=18, pady=(0, 8))
        self.ui_reader = tk.StringVar(master=readers)
        self.reader_buttons = []
        for value, title in (("command", "ADB 命令"), ("component", "手机组件（更快）")):
            button = ctk.CTkRadioButton(readers, text=title, value=value, variable=self.ui_reader,
                                        height=24, text_color=TEXT, fg_color=ACCENT,
                                        command=self._choose_reader_manually)
            button.pack(side="left", padx=(0, 20))
            self.reader_buttons.append(button)

        actions = ctk.CTkFrame(reader_card, fg_color="transparent")
        actions.pack(fill="x", padx=18, pady=(0, 12))
        self.probe_actions = {}
        for kind, (title, *_) in PROBE_ACTIONS.items():
            control = ctk.CTkButton(actions, text=title, width=96, height=32,
                                    fg_color="#EAF1FF", hover_color="#D9E7FF", text_color=ACCENT,
                                    command=lambda action=kind: self._run_probe_action(action))
            control.pack(side="left", padx=(0, 8))
            self.probe_actions[kind] = control
        self.probe_hint = ctk.CTkLabel(actions, text="连接手机后自动比对组件版本。",
                                       text_color=MUTED, font=ctk.CTkFont(size=12))
        self.probe_hint.pack(side="left", padx=(6, 0))

        # --- Card C: ADB 连接参数 ---
        adb_card = self._card(content)
        self._header(adb_card, "ADB 连接参数")
        adb_fields = ctk.CTkFrame(adb_card, fg_color="transparent")
        adb_fields.pack(fill="x", padx=(18, 6), pady=(0, 14))
        self.port = self._entry(adb_fields, "ADB 端口（0 = 自动）", autosave=True)
        self.adb_path = self._entry(adb_fields, "ADB 路径（auto = 自动查找）", autosave=True)

    def _maybe_start_qr(self):
        if self.closing or self.active_tab.get() != "系统设置":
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
            install_btn.configure(text="已是最新", fg_color="#F0F2F6", hover_color="#F0F2F6",
                                  text_color=MUTED, state='disabled')
            self.probe_hint.configure(text="手机组件与当前版本一致。")
        elif self._component_status == 'outdated':
            install_btn.configure(text="更新组件", fg_color=ACCENT, hover_color="#1D4ED8", text_color=WHITE)
            self.probe_hint.configure(text="检测到手机组件版本较旧，建议更新。")
        else:
            install_btn.configure(text="安装组件", fg_color="#EAF1FF", hover_color="#D9E7FF", text_color=ACCENT)
            self.probe_hint.configure(text="连接手机后自动比对组件版本。" if self._component_status is None
                                      else "当前手机未安装组件。")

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
            self._set_status('模型设置已保存', ACCENT)

        self.setup_panel = SetupPanel(
            self.ai_service_page, cfg, BASE_DIR / 'setup-records',
            CONTROLLER.analysis_runtime, apply,
            on_model_display_change=self._sync_model_label_from_panel,
            on_change=self._schedule_autosave,
        )
        self.setup_panel.pack(fill="both", expand=True)
        return self.setup_panel

    def _sync_model_label_from_panel(self):
        if self.setup_panel is not None:
            self.analysis_fields['model'].set(self.setup_panel.fields['model'].get().strip())
        self._model_label()

    def _switch_tab(self, tab_name):
        if tab_name not in self._pages:
            return
        if tab_name != "系统设置":
            self.cancel_qr_pairing()
        if tab_name == "AI 服务与模型":
            try:
                panel = self._ensure_setup_panel()
                if not (panel.worker and panel.worker.is_alive()):
                    panel.sync_config(self._make_config())
            except (ValueError, RuntimeError) as exc:
                messagebox.showerror("无法打开 AI 服务配置", str(exc), parent=self)
                self.active_tab.set(NAV_TABS[0])
                tab_name = NAV_TABS[0]
        self.active_tab.set(tab_name)
        for name, page in self._pages.items():
            if name == tab_name:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()
        if tab_name == NAV_TABS[0]:
            self._model_label()
        elif tab_name == "系统设置":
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

    def _autosave(self):
        self._autosave_id = None
        if self._loading or self.closing:
            return
        try:
            cfg = self._make_config()
            if cfg == self.cfg:
                return
            write_config(cfg)
            self.cfg = cfg
            self._set_status("✓ 已自动保存", "#188264")
        except (ValueError, OSError):
            self._set_status("输入尚未完成（未保存）", MUTED)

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
            for key, variable in self.salary_fields.items():
                value = c['filters'][key]
                variable.set("" if value is None else (str(int(value)) if value.is_integer() else str(value)))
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
            self.expectations_box.delete('1.0', 'end')
            self.expectations_box.insert('1.0', c['ai']['expectations'])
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
            self._set_status('暂无分析日志；AI 海投运行后会自动记录。')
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
        if not model:
            self.model_label.configure(text='当前模型：尚未选择（请前往“AI 服务与模型”配置）', text_color=MUTED)
            return
        ready = False
        if self._setup_ready_key is not None:
            try:
                from .setup.gui import readiness_key
                ready = readiness_key(self._make_config()) == self._setup_ready_key
            except ValueError:
                ready = False
        suffix = ' · 已就绪' if ready else ' · 启动时自动检测'
        self.model_label.configure(text=f'当前模型：{model}{suffix}',
                                   text_color="#188264" if ready else TEXT)

    def open_ai_setup(self):
        if not self.ai_enabled.get() or self.closing or self.device_operation is not None or CONTROLLER.snapshot()['running']:
            return
        self._switch_tab("AI 服务与模型")

    def _on_image_toggle(self):
        self._image_fields_toggle()
        self._schedule_autosave()

    def _image_fields_toggle(self):
        if self.image_enabled.get():
            self.image_area.pack(fill="x", padx=18, pady=(0, 10))
        else:
            self.image_area.pack_forget()

    def _set_status(self, text, color=MUTED):
        self.status.configure(text=text, text_color=color)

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
        for control in (self.mode_menu, self.setup_button):
            control.configure(state=task_mode)
        if self.setup_panel is not None:
            self.setup_panel.set_controls_enabled(not task_busy)
        self.resume_btn.configure(state='normal' if can_resume else 'disabled')
        self.stop_btn.configure(state='normal' if state['running'] and not state['stopping'] else 'disabled')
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
            qr = qrcode.QRCode(box_size=4, border=2)
            qr.add_data(payload)
            qr.make(fit=True)
            image = qr.make_image(fill_color="black", back_color="white").convert("RGB")
            qr_image = ImageTk.PhotoImage(image)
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
        self.qr_image_label.configure(image='')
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
            if not (self.ai_enabled.get() and kind in ('include', 'require_include')):
                keyword_filter.tags.commit_entry()
            cfg['filters'][f'{kind}_enabled'] = keyword_filter.enabled.get()
            cfg['filters'][f'{kind}_keywords'] = keyword_filter.tags.values()
        for key, variable in self.salary_fields.items():
            cfg['filters'][key] = variable.get()
        cfg['filters']['allow_negotiable_salary'] = self.allow_negotiable_salary.get()
        cfg['ai']['enabled'] = bool(self.ai_enabled.get())
        cfg['ai']['auto_apply'] = bool(self.ai_auto_apply.get())
        cfg['ai']['expectations'] = self.expectations_box.get('1.0', 'end-1c').strip()
        cfg['ai']['list_screening'] = bool(self.ai_list_screening.get())
        cfg['ai']['fast_apply_on_clear_match'] = bool(self.ai_list_screening.get() and self.ai_fast_apply.get())
        cfg['ai']['scoring']['pass_threshold'] = float(self.ai_threshold.get())
        if self.setup_panel is not None:
            self.setup_panel.export_settings(cfg)
        else:
            for key, variable in self.analysis_fields.items():
                cfg['analysis'][key] = variable.get()
            cfg['analysis']['think'] = {'关闭': False, '开启': True, '模型默认': None}[self.ai_think.get()]
        return normalize_config(cfg)

    def save(self, quiet=False):
        try:
            cfg = self._make_config()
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
            self._set_status('请先在“AI 服务与模型”中选择模型')
            self.open_ai_setup()
            return
        run_cfg['device']['serial'], run_cfg['device']['port'] = selection
        try:
            started = CONTROLLER.start(run_cfg)
        except (ValueError, RuntimeError) as err:
            messagebox.showerror("无法启动投递", str(err), parent=self)
            return
        if started:
            self._set_status("正在运行", ACCENT)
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
            self._set_status("正在继续本次任务", ACCENT)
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
        if not devices:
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
                if self.active_tab.get() == "系统设置":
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
        try:
            event = self.events.get_nowait()
        except queue.Empty:
            pass
        else:
            self._handle_device_result(*event)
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
            self.resume_notice.configure(text=f'暂停任务：{original}。继续沿用原任务设置；修改后请点“开始”创建新任务。')
            self.resume_notice.pack(fill='x', pady=(0, 8), before=self.progress_label.master)
        else:
            self.resume_notice.pack_forget()
        analysis = state.get('mode') == 'analysis'
        n, limit = state['checked'] if analysis else state['done'], state['limit']
        counts = state.get('analysis_counts', {})
        text = (f"已检查 {n}/{limit} · 通过 {counts.get('pass', 0)} · 跳过 {counts.get('skip', 0)} · "
                f"待定 {counts.get('review', 0)} · 失败 {counts.get('failure', 0)}") if analysis else f"本次任务 {n} / {limit}"
        if state.get('mode') == 'ai_delivery':
            text = (f"已投递 {n} / {limit} · 已检查 {state['checked']} · "
                    f"跳过 {counts.get('skip', 0)} · 失败 {counts.get('failure', 0)}")
        self.progress_count.configure(text=text)
        self.resume_btn.configure(text='继续只分析' if analysis else '继续投递')
        self.bar.set(n / limit if limit else 0)
        if state['stopping']:
            self.progress_label.configure(text="正在停止…")
        elif state['running']:
            self.progress_label.configure(text="正在只分析…" if analysis else "正在投递…")
        else:
            status = {'complete': '任务完成', 'stopped': '已停止', 'error': '执行中断'}.get(state['result'], '就绪')
            if state['can_resume']:
                status += "，可继续分析" if analysis else "，可继续投递"
            self.progress_label.configure(text=status)
            if self._last_result == 'running' and state['result'] in ('complete', 'stopped', 'error'):
                self._set_status(status)
        self._last_result = state['result']
        self._update_logs(state)
        self.after(350, self._poll)

    def _close(self):
        self.closing = True
        self.cancel_qr_pairing()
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
