"""Embedded AI model & service panel, plus backward-compatible SetupDialog wrapper.
Workers do I/O; Tk only renders queued results.
"""
import copy
import json
import os
from pathlib import Path
import queue
import re
import sys
import threading
import tkinter as tk
from tkinter import messagebox
import uuid

import customtkinter as ctk

from .catalog import candidate
from .config import normalize_setup
from .service import (
    ModelPull, available_model_names, delete_model, download_preview_by_name,
    inspect_service, model_config, service_scope, start_existing_local_service,
    trial_job,
)
from ..analysis.contracts import AnalysisError
from ..analysis.desktop import digest
from ..analysis.prompts import default_ai_prompts, user_prompts_path
from ..analysis.settings import normalize_analysis
from ..app_log import log_error, log_info
from ..diagnostics import Records
from ..theme import (
    ACCENT, ACCENT_SOFT, ACCENT_SOFT_HOVER, BG, BORDER, DANGER, FS_BODY,
    FS_CAPTION, FS_INPUT, FS_TITLE, MUTED, NEUTRAL_BG, SUCCESS_SOFT,
    SUCCESS_TEXT, SURFACE, TEXT, WHITE, card, danger_button, primary_button,
    secondary_button,
)

THINK_TO_LABEL = {False: '关闭', True: '开启', None: '模型默认'}
LABEL_TO_THINK = {v: k for k, v in THINK_TO_LABEL.items()}

# 4 curated tiers shown to everyday users; full model name is editable in Advanced.
CURATED_MODELS = (
    ('qwen3:1.7b-q4_K_M', '极速', '1.3 GB'),
    ('qwen3:4b-instruct-2507-q4_K_M', '均衡', '2.3 GB'),
    ('qwen2.5:7b-instruct-q4_K_M', '主力', '4.4 GB'),
    ('qwen3:8b-q4_K_M', '精细', '4.9 GB'),
)
CURATED_BY_NAME = {name: (tier, size_str) for name, tier, size_str in CURATED_MODELS}


def readiness_key(config):
    return digest({'analysis': config['analysis'], 'setup': {k: config['setup'][k] for k in
                  ('service_location', 'manual_override', 'estimated_concurrency')}})


def size(value):
    return '未知' if value is None else f'{value / 1024**3:.2f} GiB'


def display_model_name(model_name):
    """Short friendly display name for a model."""
    name = (model_name or '').strip()
    if not name:
        return ''
    if name in CURATED_BY_NAME:
        tier, _ = CURATED_BY_NAME[name]
        base = name.split(':', 1)[0].capitalize()
        return f'{tier} · {base}'
    return name


def report_text(report):
    host = report['client_hardware']
    lines = [
        f"桌面所在设备：{host.get('system') or '未知'} / {host.get('system_version') or '系统构建未知'} / {host.get('architecture') or '未知'}",
        f"内存 总量 {size(host.get('ram_total_bytes'))} / 当前可用 {size(host.get('ram_available_bytes'))}",
    ]
    for gpu in host.get('gpus', []):
        lines.append(f"显卡 {gpu['name']}：总量 {size(gpu.get('total_bytes'))} / 可用 {size(gpu.get('free_bytes'))}")
    if not host.get('gpus'):
        lines.append('显卡及显存：未知')
    lines += [
        f"目标服务：{'远程；硬件未知，本机数据不适用' if report['service_scope'] == 'remote' else '本机；尚未完成运行资源验证'}",
        '服务状态：' + {
            'ready': '已连接，模型存在',
            'model_missing': '服务可连接，但缺少所选模型',
            'model_not_selected': '未选择模型',
            'incompatible': '模型不支持文本分析',
            'needs_override': '存在资源风险',
            'service_error': '无法完成服务检查',
        }.get(report['status'], '未知'),
    ]
    if report.get('service'):
        lines.append('服务版本：' + report['service']['version'])
        lines.append('已有模型：' + ('、'.join(report['service']['available_models']) or '无'))
    lines += report.get('warnings', []) + [report.get('error', ''), report.get('threshold_warning', '')]
    return '\n'.join(filter(None, lines))


def trial_text(report):
    lines = [
        f"试跑状态：{'完成结构校验与评分' if report['status'] == 'complete' else '失败'}",
        f"实际分析耗时：{report['elapsed_s']:.3f} 秒（含请求和客户端校验）",
        '服务端硬件：' + ('未知；没有使用本机硬件推断远程占用' if report['service_scope'] == 'remote' else '见已完成采样'),
    ]
    rows = report.get('resource_samples', [])
    model = report['parameters']['model']
    residency = [m.get('size_vram') for row in rows for m in (row.get('service_residency') or {}).get('models', [])
                 if m.get('name') == model and type(m.get('size_vram')) is int]
    lines.append('服务报告模型 GPU 驻留采样最大值：' + size(max(residency) if residency else None))
    lines.extend([report.get('error', ''), report.get('resource_note', ''), '一次试跑不证明筛选质量，不校准阈值。'])
    return '\n'.join(filter(None, lines))


class SetupPanel(ctk.CTkFrame):
    """Compact AI model & service settings card embedded in the unified Settings page."""

    def __init__(self, master, config, records_root, runtime, on_apply, *,
                 on_model_display_change=None, on_change=None, on_service_status=None):
        super().__init__(master, fg_color="transparent")
        self.config = copy.deepcopy(config)
        self.runtime = runtime
        self.on_apply = on_apply
        self.on_model_display_change = on_model_display_change
        self.on_change = on_change
        self.on_service_status = on_service_status
        self.records_root = Path(records_root) / uuid.uuid4().hex
        self.events, self.stopped = queue.Queue(), threading.Event()
        self.worker = None
        self.pull = None
        self.closing = False
        self.report = None
        self.report_key = None
        self.trial_context = None
        self.controls = []
        self.installed_models = None
        self.option_names = {}
        self.service_connected = None  # None | True | False
        self._apply_when_ready = False
        self._auto_inspect_id = None
        self._suspend_traces = False
        self._last_message = ''
        self._user_picked_model = False
        self._external_locked = False

        # --- Card: AI 模型 ---
        model_card = card(self)

        # Row 1: Title + Ollama service status + optional start button
        top = ctk.CTkFrame(model_card, fg_color="transparent")
        top.pack(fill="x", padx=18, pady=(14, 10))
        ctk.CTkLabel(top, text="AI 模型", font=ctk.CTkFont(size=FS_TITLE, weight="bold"),
                     text_color=TEXT).pack(side="left")

        status_box = ctk.CTkFrame(top, fg_color="transparent")
        status_box.pack(side="right")
        self.start_local_btn = secondary_button(
            status_box, text="启动服务", height=26, width=78, corner_radius=7,
            font=ctk.CTkFont(size=FS_CAPTION), command=self.start_local)
        self.controls.append(self.start_local_btn)
        self.service_dot = ctk.CTkLabel(status_box, text="●", font=ctk.CTkFont(size=11), text_color=MUTED)
        self.service_dot.pack(side="left", padx=(0, 5))
        self.service_status_label = ctk.CTkLabel(status_box, text="Ollama 未检测",
                                                 font=ctk.CTkFont(size=FS_CAPTION), text_color=MUTED)
        self.service_status_label.pack(side="left")

        # Keep search_query var for programmatic filtering/tests.
        self.search_query = tk.StringVar(master=self)

        # Row 2: Model dropdown + status badge + Download / Cancel button
        model_row = ctk.CTkFrame(model_card, fg_color="transparent")
        model_row.pack(fill="x", padx=18, pady=(0, 8))
        self.model_menu = ctk.CTkOptionMenu(
            model_row, values=['请选择模型'], command=self._select_model, height=34,
            fg_color=SURFACE, button_color="#E6ECF5", button_hover_color="#D5DDEB",
            text_color=TEXT, dropdown_fg_color=WHITE, dropdown_text_color=TEXT)
        self.model_menu.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.controls.append(self.model_menu)

        self.install_badge = ctk.CTkLabel(
            model_row, text="待检测", text_color=MUTED, fg_color=NEUTRAL_BG,
            corner_radius=7, height=28, padx=10, font=ctk.CTkFont(size=FS_CAPTION))
        self.install_badge.pack(side="left", padx=(0, 6))

        self.download_btn = primary_button(
            model_row, text="下载", height=32, width=68, corner_radius=8, command=self.download)
        self.controls.append(self.download_btn)

        self.delete_btn = danger_button(
            model_row, text="卸载", height=32, width=68, corner_radius=8, command=self.uninstall_model)
        self.controls.append(self.delete_btn)

        self.cancel_btn = danger_button(
            model_row, text="取消", height=32, width=68, corner_radius=8, command=self.cancel)

        # Download progress bar (shown only during download)
        self.progress_row = ctk.CTkFrame(model_card, fg_color="transparent")
        self.download_bar = ctk.CTkProgressBar(self.progress_row, height=7, progress_color=ACCENT, fg_color="#DDE5F2")
        self.download_bar.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.download_bar.set(0)
        self.download_pct = ctk.CTkLabel(self.progress_row, text="0%", width=44, anchor="e",
                                         text_color=MUTED, font=ctk.CTkFont(size=FS_CAPTION))
        self.download_pct.pack(side="right")

        # Single-line error feedback (shown only on error)
        self.error_label = ctk.CTkLabel(model_card, text="", text_color=DANGER,
                                        font=ctk.CTkFont(size=FS_CAPTION), anchor="w")

        # Row 3: Prompt customization entry + Advanced toggle
        footer_row = ctk.CTkFrame(model_card, fg_color="transparent")
        footer_row.pack(fill="x", padx=18, pady=(2, 12))
        self.prompt_btn = secondary_button(
            footer_row, text="编辑提示词", height=28, width=88, corner_radius=7,
            font=ctk.CTkFont(size=FS_CAPTION), command=self.open_prompts_file)
        self.prompt_btn.pack(side="left", padx=(0, 6))
        self.controls.append(self.prompt_btn)
        self.prompt_reset_btn = ctk.CTkButton(
            footer_row, text="恢复默认", height=28, width=72, corner_radius=7,
            fg_color=NEUTRAL_BG, hover_color="#E1E6EF", text_color=MUTED,
            font=ctk.CTkFont(size=FS_CAPTION), command=self.reset_prompts_file)
        self.controls.append(self.prompt_reset_btn)
        self.prompt_badge = ctk.CTkLabel(
            footer_row, text="已自定义", text_color=ACCENT, fg_color=ACCENT_SOFT,
            corner_radius=6, height=24, padx=8, font=ctk.CTkFont(size=11))
        self._refresh_prompt_badge()

        self.advanced_open = False
        self.advanced_button = ctk.CTkButton(
            footer_row, text="高级参数  ▸", height=28, width=96, anchor="e",
            fg_color="transparent", hover_color="#EBF0F9", text_color=MUTED,
            font=ctk.CTkFont(size=FS_CAPTION, weight="bold"), command=self.toggle_advanced)
        self.advanced_button.pack(side="right")

        # --- Collapsible Advanced Parameters ---
        self.advanced = ctk.CTkFrame(model_card, fg_color="transparent")
        self.fields = {
            key: tk.StringVar(
                master=self,
                value=str(config['setup'][key] if key == 'estimated_concurrency' else config['analysis'][key]),
            )
            for key in ('base_url', 'model', 'num_ctx', 'num_predict', 'timeout', 'check_limit', 'estimated_concurrency')
        }
        self.think = tk.StringVar(master=self, value=THINK_TO_LABEL[config['analysis']['think']])
        self.location = tk.StringVar(master=self, value='远程' if service_scope(
            config['analysis']['base_url'], config['setup']['service_location']) == 'remote' else '本机')
        self.override = tk.BooleanVar(master=self, value=config['setup']['manual_override'])

        ctk.CTkFrame(self.advanced, fg_color=BORDER, height=1, corner_radius=0).pack(fill="x", pady=(0, 10))

        for key, label, placeholder in (
            ('model', '模型名', '如 qwen2.5:7b-instruct-q4_K_M'),
            ('base_url', '服务地址', 'http://127.0.0.1:11434'),
        ):
            row = ctk.CTkFrame(self.advanced, fg_color="transparent")
            row.pack(fill="x", pady=3)
            ctk.CTkLabel(row, text=label, width=92, anchor="w", text_color=MUTED,
                         font=ctk.CTkFont(size=FS_CAPTION)).pack(side="left")
            entry = ctk.CTkEntry(row, textvariable=self.fields[key], height=30,
                                 border_color=BORDER, fg_color=WHITE, text_color=TEXT,
                                 placeholder_text=placeholder)
            entry.pack(side="left", fill="x", expand=True)
            entry.bind('<Return>', lambda _e: (self.winfo_toplevel().focus_set(), self._notify_change()))
            self.controls.append(entry)

        # Compact 2-column numeric parameters
        grid = ctk.CTkFrame(self.advanced, fg_color="transparent")
        grid.pack(fill="x", pady=(4, 4))
        grid.grid_columnconfigure((0, 1), weight=1, uniform="adv")
        for idx, (key, label) in enumerate((
            ('timeout', '超时（秒）'), ('num_ctx', '上下文长度'),
            ('num_predict', '最大输出'), ('estimated_concurrency', '并发数'),
        )):
            cell = ctk.CTkFrame(grid, fg_color="transparent")
            cell.grid(row=idx // 2, column=idx % 2, sticky="ew", padx=(0, 12 if idx % 2 == 0 else 0), pady=3)
            ctk.CTkLabel(cell, text=label, width=92, anchor="w", text_color=MUTED,
                         font=ctk.CTkFont(size=FS_CAPTION)).pack(side="left")
            entry = ctk.CTkEntry(cell, textvariable=self.fields[key], height=30,
                                 border_color=BORDER, fg_color=WHITE, text_color=TEXT)
            entry.pack(side="left", fill="x", expand=True)
            entry.bind('<Return>', lambda _e: (self.winfo_toplevel().focus_set(), self._notify_change()))
            self.controls.append(entry)

        opt_row = ctk.CTkFrame(self.advanced, fg_color="transparent")
        opt_row.pack(fill="x", pady=(4, 2))
        ctk.CTkLabel(opt_row, text="服务位置", width=62, anchor="w", text_color=MUTED,
                     font=ctk.CTkFont(size=FS_CAPTION)).pack(side="left")
        loc_menu = ctk.CTkOptionMenu(opt_row, variable=self.location, values=['本机', '远程'], width=86, height=30,
                                     fg_color=SURFACE, button_color="#E6ECF5", button_hover_color="#D5DDEB",
                                     text_color=TEXT, dropdown_fg_color=WHITE, dropdown_text_color=TEXT)
        loc_menu.pack(side="left", padx=(0, 14))
        self.controls.append(loc_menu)

        ctk.CTkLabel(opt_row, text="思考模式", width=62, anchor="w", text_color=MUTED,
                     font=ctk.CTkFont(size=FS_CAPTION)).pack(side="left")
        think_menu = ctk.CTkOptionMenu(opt_row, variable=self.think, values=['关闭', '开启', '模型默认'],
                                       width=98, height=30, fg_color=SURFACE, button_color="#E6ECF5",
                                       button_hover_color="#D5DDEB", text_color=TEXT,
                                       dropdown_fg_color=WHITE, dropdown_text_color=TEXT)
        think_menu.pack(side="left", padx=(0, 14))
        self.controls.append(think_menu)

        override_cb = ctk.CTkCheckBox(opt_row, text="资源不足仍运行", variable=self.override,
                                      text_color=TEXT, checkbox_width=18, checkbox_height=18,
                                      fg_color=ACCENT, font=ctk.CTkFont(size=FS_CAPTION))
        override_cb.pack(side="left")
        self.controls.append(override_cb)

        self.search_query.trace_add('write', lambda *_: self.render_models())
        self._service_address = self.fields['base_url'].get().strip()
        self._model_name = self.fields['model'].get().strip()
        self.fields['base_url'].trace_add('write', self._service_changed)
        self.fields['model'].trace_add('write', self._model_changed)
        for key in ('num_ctx', 'num_predict', 'timeout', 'estimated_concurrency'):
            self.fields[key].trace_add('write', self._param_changed)
        self.think.trace_add('write', self._param_changed)
        self.location.trace_add('write', self._param_changed)
        self.override.trace_add('write', self._param_changed)
        self.render_models()
        self._update_install_badge()
        self._poll_id = self.after(80, self.poll)

    def _notify_change(self, *_):
        if not self._suspend_traces and self.on_change is not None:
            self.on_change()

    def _param_changed(self, *_):
        if self._suspend_traces:
            return
        self._notify_change()
        self._schedule_auto_inspect()

    def _schedule_auto_inspect(self):
        if self.closing or self._suspend_traces:
            return
        if self._auto_inspect_id is not None:
            try:
                self.after_cancel(self._auto_inspect_id)
            except tk.TclError:
                pass
        self._auto_inspect_id = self.after(800, self._run_auto_inspect)

    def _run_auto_inspect(self):
        self._auto_inspect_id = None
        if self.closing or (self.worker and self.worker.is_alive()):
            return
        if self.service_connected is not None:
            self.inspect(apply=True, silent=True)

    def _refresh_prompt_badge(self):
        custom = user_prompts_path().is_file()
        if custom:
            self.prompt_badge.pack(side="left", padx=(0, 6))
            self.prompt_reset_btn.pack(side="left")
        else:
            self.prompt_badge.pack_forget()
            self.prompt_reset_btn.pack_forget()

    def open_prompts_file(self):
        if self._external_locked:
            return
        target = user_prompts_path()
        try:
            if not target.is_file():
                defaults = default_ai_prompts()
                payload = {
                    'schema_version': 1,
                    'list_screen': defaults['list_screen'],
                    'jd_score': defaults['jd_score'],
                }
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
            self._refresh_prompt_badge()
            if sys.platform == 'win32':
                os.startfile(str(target))
            else:
                messagebox.showinfo('提示词文件', str(target), parent=self.winfo_toplevel())
        except OSError as exc:
            self.show(f'无法打开提示词文件：{exc}', is_error=True)

    def reset_prompts_file(self):
        if self._external_locked:
            return
        target = user_prompts_path()
        try:
            if target.is_file():
                target.unlink()
            self._refresh_prompt_badge()
            self._clear_error()
        except OSError as exc:
            self.show(f'恢复默认失败：{exc}', is_error=True)

    def sync_config(self, config):
        """Sync non-destructive config changes (e.g. expectations/threshold) from main Desktop."""
        self.config = copy.deepcopy(config)

    def export_settings(self, cfg):
        """Write current panel analysis/setup values into cfg dict (single source of truth)."""
        for key in ('base_url', 'model', 'check_limit', 'timeout', 'num_ctx', 'num_predict'):
            cfg['analysis'][key] = self.fields[key].get().strip()
        cfg['analysis']['think'] = LABEL_TO_THINK[self.think.get()]
        cfg['setup']['service_location'] = 'local' if self.location.get() == '本机' else 'remote'
        cfg['setup']['manual_override'] = bool(self.override.get())
        raw_concurrency = self.fields['estimated_concurrency'].get().strip()
        try:
            cfg['setup']['estimated_concurrency'] = int(raw_concurrency)
        except ValueError as exc:
            raise ValueError('并发数必须是整数') from exc

    def load_settings(self, cfg):
        """Load analysis/setup fields from normalized cfg without firing stale alerts."""
        self._suspend_traces = True
        try:
            self.config = copy.deepcopy(cfg)
            for key in ('base_url', 'model', 'check_limit', 'timeout', 'num_ctx', 'num_predict'):
                self.fields[key].set(str(cfg['analysis'][key]))
            self.fields['estimated_concurrency'].set(str(cfg['setup']['estimated_concurrency']))
            self.think.set(THINK_TO_LABEL[cfg['analysis']['think']])
            self.location.set('远程' if service_scope(
                cfg['analysis']['base_url'], cfg['setup']['service_location']) == 'remote' else '本机')
            self.override.set(bool(cfg['setup']['manual_override']))
            self._service_address = self.fields['base_url'].get().strip()
            self._model_name = self.fields['model'].get().strip()
        finally:
            self._suspend_traces = False
        self.render_models()
        self._update_install_badge()

    def _clear_error(self):
        self.error_label.configure(text="")
        self.error_label.pack_forget()

    def show(self, text, detail=None, *, is_error=False):
        self._last_message = text
        if is_error:
            log_error("%s", detail or text)
            first_line = str(text).splitlines()[0] if text else ''
            self.error_label.configure(text=first_line)
            self.error_label.pack(fill="x", padx=18, pady=(0, 6))
        else:
            log_info("%s", detail or text)
            self._clear_error()

    def _update_service_indicator(self):
        if self.service_connected is True:
            self.service_dot.configure(text_color=SUCCESS_TEXT)
            self.service_status_label.configure(text="Ollama 已连接", text_color=SUCCESS_TEXT)
            self.start_local_btn.pack_forget()
        elif self.service_connected is False:
            self.service_dot.configure(text_color=DANGER)
            self.service_status_label.configure(text="Ollama 未连接", text_color=DANGER)
            if self.location.get() == '本机':
                self.start_local_btn.pack(side="right", padx=(8, 0))
            else:
                self.start_local_btn.pack_forget()
        else:
            self.service_dot.configure(text_color=MUTED)
            self.service_status_label.configure(text="Ollama 未检测", text_color=MUTED)
            self.start_local_btn.pack_forget()
        if self.on_service_status is not None:
            self.on_service_status(self.service_connected, self.installed_models)

    def _update_install_badge(self):
        selected = self.fields['model'].get().strip()
        busy = bool(self.worker and self.worker.is_alive())
        if not selected:
            self.install_badge.configure(text="未选择", text_color=MUTED, fg_color=NEUTRAL_BG)
            self.download_btn.pack_forget()
            self.delete_btn.pack_forget()
            return
        if self.installed_models is None:
            self.install_badge.configure(text="待检测", text_color=MUTED, fg_color=NEUTRAL_BG)
            self.delete_btn.pack_forget()
            if not busy:
                self.download_btn.pack(side="left")
            return
        installed = selected in self.installed_models or any(
            m == selected or m == f"{selected}:latest" for m in self.installed_models
        )
        if installed:
            self.install_badge.configure(text="已安装", text_color=SUCCESS_TEXT, fg_color=SUCCESS_SOFT)
            self.download_btn.pack_forget()
            if not busy:
                self.delete_btn.pack(side="left")
        else:
            self.install_badge.configure(text="未安装", text_color=MUTED, fg_color=NEUTRAL_BG)
            self.delete_btn.pack_forget()
            if not busy:
                self.download_btn.pack(side="left")

    def current(self):
        cfg = copy.deepcopy(self.config)
        self.export_settings(cfg)
        cfg['analysis'] = normalize_analysis(cfg['analysis'])
        cfg['setup'] = normalize_setup(cfg['setup'])
        try:
            model_config(cfg)
        except AnalysisError as exc:
            raise ValueError(str(exc)) from exc
        return cfg

    def _service_changed(self, *_):
        if self._suspend_traces:
            return
        address = self.fields['base_url'].get().strip()
        if address == self._service_address:
            return
        self._service_address = address
        self.installed_models = None
        self.service_connected = None
        self.report = self.report_key = self.trial_context = None
        self._apply_when_ready = False
        self.render_models()
        self._update_service_indicator()
        self._update_install_badge()
        if self.on_model_display_change is not None:
            self.on_model_display_change()
        self._notify_change()
        self._schedule_auto_inspect()

    def render_models(self):
        curated_names = [name for name, _, _ in CURATED_MODELS]
        names = list(dict.fromkeys(curated_names + (self.installed_models or [])))
        selected = self.fields['model'].get().strip() if hasattr(self, 'fields') else ''
        if selected and selected not in names:
            names.append(selected)
        query = self.search_query.get().strip().casefold()
        size_query = re.compile(r'(?<![\d.])' + re.escape(query) + r'(?![\d.])') if re.fullmatch(r'\d+(?:\.\d+)?b', query) else None
        self.option_names = {}
        for name in names:
            if name in CURATED_BY_NAME:
                tier, size_str = CURATED_BY_NAME[name]
                base = name.split(':', 1)[0].capitalize()
                label = f"{tier} · {base} · {size_str}"
            else:
                label = name
            searchable = (label + ' ' + name).casefold()
            if query and not (size_query.search(searchable) if size_query else query in searchable):
                continue
            self.option_names[label] = name
        labels = list(self.option_names)
        self.model_menu.configure(values=labels or ['没有匹配的模型'])
        chosen = next((label for label, name in self.option_names.items() if name == selected), None)
        self.model_menu.set(chosen or '请选择模型' if labels else '没有匹配的模型')

    def _select_model(self, label):
        name = self.option_names.get(label)
        if name:
            self._user_picked_model = True
            self.choose(name)

    def choose(self, name):
        self.fields['model'].set(name)

    def _model_changed(self, *_):
        if self._suspend_traces:
            return
        name = self.fields['model'].get().strip()
        if name != self._model_name:
            self._model_name = name
            self.report = self.report_key = self.trial_context = None
            self._apply_when_ready = False
            self._clear_error()
            if self.on_model_display_change is not None:
                self.on_model_display_change()
            self._notify_change()
            self._schedule_auto_inspect()
        self.render_models()
        self._update_install_badge()

    def toggle_advanced(self):
        self.advanced_open = not self.advanced_open
        if self.advanced_open:
            self.advanced.pack(fill='x', padx=18, pady=(0, 14))
        else:
            self.advanced.pack_forget()
        self.advanced_button.configure(text='高级参数  ▾' if self.advanced_open else '高级参数  ▸')

    def set_controls_enabled(self, enabled):
        self._external_locked = not enabled
        state = 'normal' if enabled and not (self.worker and self.worker.is_alive()) else 'disabled'
        for control in self.controls:
            control.configure(state=state)

    def ensure_checked(self):
        """Trigger a silent background service check when disconnected or model unverified."""
        if self._external_locked or (self.worker and self.worker.is_alive()):
            return
        selected = self.fields['model'].get().strip()
        needs_mount = (
            self.service_connected is not True
            or not selected
            or (self.installed_models is not None and selected not in self.installed_models)
        )
        if needs_mount:
            self.inspect(apply=True, silent=True)

    def refresh_models(self):
        try:
            cfg = self.current()
            self.launch('models', lambda records: available_model_names(cfg), cfg)
        except ValueError as exc:
            self.show(str(exc), is_error=True)

    def start_local(self):
        try:
            cfg = self.current()
            self.launch('start', lambda records: start_existing_local_service(cfg), cfg)
        except ValueError as exc:
            self.show(str(exc), is_error=True)

    def use_selected(self):
        self.inspect(apply=True)

    def launch(self, kind, function, cfg, *, silent=False):
        if self.worker and self.worker.is_alive():
            return
        if self.runtime.pending is not None and self.runtime.pending.is_alive():
            if not silent:
                self.show('上次请求尚未退出，请稍后再试', is_error=True)
            return
        self.stopped = threading.Event()
        if kind != 'inspect':
            self._apply_when_ready = False
        self.report = None
        self.report_key = None
        for control in self.controls:
            control.configure(state='disabled')
        if kind == 'download':
            self.download_btn.pack_forget()
            self.delete_btn.pack_forget()
            self.cancel_btn.pack(side='left')
            self.download_bar.set(0)
            self.download_pct.configure(text='0%')
            self.progress_row.pack(fill='x', padx=18, pady=(0, 8))
        elif not silent:
            self.download_btn.pack_forget()
            self.delete_btn.pack_forget()
            self.cancel_btn.pack(side='left')
        if not silent:
            self._clear_error()
        key = readiness_key(cfg)

        def work():
            records = None
            try:
                records = Records(self.records_root)
                value = function(records)
                records.write('setup_operation', {'kind': kind, 'config_key': key, 'result': value})
                self.events.put(('done', kind, key, value))
            except Exception as exc:
                message = str(exc)
                if records is not None:
                    try:
                        records.write('setup_error', {'kind': kind, 'config_key': key,
                                      'error_type': type(exc).__name__, 'message': message,
                                      'cancelled': self.stopped.is_set()})
                    except (OSError, ValueError):
                        message += '\n诊断记录写入失败；以上为原始操作错误。'
                self.events.put(('error', kind, key, message))

        self.worker = threading.Thread(target=work, daemon=True, name='BossApply-setup')
        self.worker.start()

    def inspect(self, *, apply=False, silent=False):
        self._apply_when_ready = apply
        try:
            cfg = self.current()
            self.launch('inspect', lambda records: inspect_service(cfg), cfg, silent=silent)
        except ValueError as exc:
            if not silent:
                self.show(str(exc), is_error=True)

    def download(self):
        try:
            cfg = self.current()
            preview = download_preview_by_name(cfg)
        except ValueError as exc:
            self.show(str(exc), is_error=True)
            return
        size_line = size(preview['bytes']) if preview.get('bytes') else '未知（自定义模型，未经验证）'
        text = f"模型：{preview['model']}\n大小：{size_line}\n目标：{preview['service']}\n\n确认开始下载？"
        if not messagebox.askyesno('下载模型', text, parent=self.winfo_toplevel()):
            return

        def download_task(records):
            events = self.events
            self.pull = ModelPull(
                cfg, preview, records, lambda event: events.put(('progress', '', '', event)),
                runtime=self.runtime, allow_unverified=bool(preview.get('unverified')),
            )
            if self.stopped.is_set():
                self.pull.cancel()
            self.pull.run(user_requested=True)
            return inspect_service(cfg)

        self.launch('download', download_task, cfg)

    def uninstall_model(self):
        if self._external_locked or (self.worker and self.worker.is_alive()):
            return
        try:
            cfg = self.current()
        except ValueError as exc:
            self.show(str(exc), is_error=True)
            return
        model = cfg['analysis']['model']
        if not model:
            return
        if not messagebox.askyesno(
            '卸载模型', f'确定从 Ollama 卸载模型 {model}？\n\n卸载后如需再次使用需重新下载。',
            parent=self.winfo_toplevel(),
        ):
            return
        self.launch('delete', lambda records: delete_model(cfg), cfg)

    def apply(self):
        try:
            cfg = self.current()
            if not self.report or not self.report.get('ready') or readiness_key(cfg) != self.report_key:
                raise ValueError('请先检测当前服务与模型')
            cfg['setup']['welcome_seen'] = True
            if self.trial_context:
                cfg['setup']['last_trial_context'] = self.trial_context
            self.on_apply(cfg, self.report_key)
            if self.winfo_exists():
                self.show('模型已就绪', detail=report_text(self.report))
        except (OSError, ValueError) as exc:
            self.show(str(exc), is_error=True)

    def cancel(self):
        self.stopped.set()
        if self.pull:
            self.pull.cancel()
        self.show('已取消操作')

    def shutdown(self):
        self.closing = True
        self.cancel()
        for timer_attr in ('_poll_id', '_auto_inspect_id'):
            token = getattr(self, timer_attr, None)
            if token is not None:
                try:
                    self.after_cancel(token)
                except tk.TclError:
                    pass
                setattr(self, timer_attr, None)

    def _auto_mount_installed_model(self, installed):
        """If no history model is set (or saved one is missing) and user hasn't picked one, mount first installed."""
        if not installed or self._user_picked_model:
            return
        current = self.fields['model'].get().strip()
        if not current or current not in installed:
            self._suspend_traces = True
            try:
                self.fields['model'].set(installed[0])
                self._model_name = installed[0]
            finally:
                self._suspend_traces = False
            self.render_models()
            if self.on_model_display_change is not None:
                self.on_model_display_change()
            self._notify_change()

    def poll(self):
        if not self.winfo_exists():
            return
        try:
            while True:
                status, kind, key, value = self.events.get_nowait()
                if status == 'progress':
                    if not self.stopped.is_set():
                        completed = value.get('completed')
                        total = value.get('total')
                        if isinstance(completed, int) and isinstance(total, int) and total > 0:
                            ratio = max(0.0, min(1.0, completed / total))
                            self.download_bar.set(ratio)
                            self.download_pct.configure(text=f"{int(round(ratio * 100))}%")
                    continue
                control_state = 'disabled' if self._external_locked else 'normal'
                for control in self.controls:
                    control.configure(state=control_state)
                self.cancel_btn.pack_forget()
                self.progress_row.pack_forget()
                self.pull = None
                try:
                    current_key = readiness_key(self.current())
                except ValueError:
                    current_key = None
                if self.stopped.is_set():
                    self._update_install_badge()
                    self.show('操作已取消')
                elif key != current_key:
                    self._update_install_badge()
                    self.show('设置已变化，旧结果已丢弃')
                elif status == 'error':
                    if kind in ('models', 'start'):
                        self.service_connected = False
                        self._update_service_indicator()
                    self._update_install_badge()
                    self.show(value, is_error=True)
                elif kind == 'delete':
                    self.installed_models = value
                    self.service_connected = True
                    self.report = self.report_key = self.trial_context = None
                    self.render_models()
                    self._update_service_indicator()
                    self._update_install_badge()
                    self.show('模型已卸载')
                elif kind in ('models', 'start'):
                    self.installed_models = value
                    self.service_connected = True
                    self._auto_mount_installed_model(value)
                    self.render_models()
                    self._update_service_indicator()
                    self._update_install_badge()
                    self.show('已连接 Ollama 服务')
                elif kind == 'trial':
                    self.show('试跑完成', detail=trial_text(value))
                    self.trial_context = value.get('trial_context')
                else:
                    self.report, self.report_key = value, key
                    svc = value.get('service') or {}
                    self.service_connected = bool(svc.get('connected'))
                    names = svc.get('available_models')
                    if isinstance(names, list) and all(isinstance(name, str) and name.strip() for name in names):
                        self.installed_models = list(dict.fromkeys(names))
                        if kind == 'inspect':
                            self._auto_mount_installed_model(self.installed_models)
                        self.render_models()
                    self._update_service_indicator()
                    self._update_install_badge()
                    if value.get('status') == 'service_error':
                        self.show('连接失败：请确认 Ollama 已启动', detail=report_text(value), is_error=True)
                    else:
                        self.show('检测完成', detail=report_text(value))
                    if self._apply_when_ready and value.get('ready'):
                        self._apply_when_ready = False
                        self.apply()
                        if not self.winfo_exists():
                            return
                if self.on_model_display_change is not None:
                    self.on_model_display_change()
        except queue.Empty:
            pass
        if not self.closing and self.winfo_exists():
            self._poll_id = self.after(80, self.poll)


class SetupDialog(ctk.CTkToplevel):
    """Standalone modal wrapper around SetupPanel (kept for backward compatibility)."""

    def __init__(self, master, config, records_root, runtime, on_apply):
        super().__init__(master, fg_color=BG)
        self.title('AI 模型设置')
        self.geometry('760x520')
        self._closing = False
        self.protocol('WM_DELETE_WINDOW', self.close)
        scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
        scroll.pack(fill='both', expand=True, padx=16, pady=12)

        def apply_and_close(cfg, ready_key):
            on_apply(cfg, ready_key)
            self.close()

        self.panel = SetupPanel(scroll, config, records_root, runtime, apply_and_close)
        self.panel.pack(fill='both', expand=True)
        self.config = self.panel.config
        self._close_poll_id = self.after(80, self._check_close)
        self.transient(master)
        self.grab_set()

    def _check_close(self):
        if not self.winfo_exists():
            return
        if self._closing and (self.panel.worker is None or not self.panel.worker.is_alive()):
            self.close()
            return
        self._close_poll_id = self.after(80, self._check_close)

    def close(self):
        if self.panel.worker and self.panel.worker.is_alive():
            self._closing = True
            self.panel.cancel()
            return
        self.panel.shutdown()
        try:
            self.after_cancel(self._close_poll_id)
        except tk.TclError:
            pass
        self.grab_release()
        self.destroy()

    def __getattr__(self, name):
        return getattr(self.panel, name)

    def __setattr__(self, name, value):
        if name in ('panel', '_closing', '_close_poll_id', 'config') or 'panel' not in self.__dict__:
            super().__setattr__(name, value)
            if name == 'config' and 'panel' in self.__dict__:
                self.panel.config = value
        elif hasattr(self.__dict__['panel'], name):
            setattr(self.__dict__['panel'], name, value)
        else:
            super().__setattr__(name, value)
