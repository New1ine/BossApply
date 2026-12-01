"""Embedded AI model & service panel, plus backward-compatible SetupDialog wrapper.
Workers do I/O; Tk only renders queued results.
"""
import copy
import json
from pathlib import Path
import queue
import re
import threading
import tkinter as tk
from tkinter import filedialog, messagebox
import uuid

import customtkinter as ctk

from .catalog import CANDIDATES, candidate
from .config import normalize_setup
from .hardware import portable_root
from .service import (ModelPull, download_preview, inspect_service, model_config, service_scope,
                      trial_job, available_model_names, start_existing_local_service)
from ..analysis.desktop import digest
from ..analysis.contracts import AnalysisError
from ..analysis.settings import normalize_analysis
from ..diagnostics import Records
from ..theme import (
    ACCENT, BG, BORDER, FS_BODY, FS_CAPTION, FS_INPUT, FS_TITLE, LOG_BG, MUTED,
    SURFACE, TEXT, WHITE, bind_dynamic_wrap, bind_textbox_scroll, card,
    danger_button, primary_button, secondary_button,
)

THINK_TO_LABEL = {False: '关闭', True: '开启', None: '模型默认'}
LABEL_TO_THINK = {v: k for k, v in THINK_TO_LABEL.items()}
MODEL_LABELS = {
    'qwen3.5:4b-q4_K_M': 'Qwen3.5 4B（轻量中文 · 约 3.1 GiB）',
    'qwen2.5:7b-instruct-q4_K_M': 'Qwen2.5 7B（主力中文 · 约 4.4 GiB）',
    'qwen3:8b-q4_K_M': 'Qwen3 8B（大参数 · 约 4.9 GiB）',
    'qwen3:4b-instruct-2507-q4_K_M': 'Qwen3 4B（指令微调 · 约 2.3 GiB）',
    'qwen2.5:3b-instruct-q4_K_M': 'Qwen2.5 3B（轻快省显存 · 约 1.8 GiB）',
    'qwen3:1.7b-q4_K_M': 'Qwen3 1.7B（极速低配 · 约 1.3 GiB）',
    'qwen3:0.6b-q4_K_M': 'Qwen3 0.6B（超小体积 · 约 0.5 GiB）',
    'llama3.2:3b-instruct-q4_K_M': 'Llama3.2 3B（英文偏重 · 约 1.9 GiB）',
}


def readiness_key(config):
    return digest({'analysis': config['analysis'], 'setup': {k: config['setup'][k] for k in
                  ('service_location', 'manual_override', 'estimated_concurrency')}})


def size(value):
    return '未知' if value is None else f'{value / 1024**3:.2f} GiB'


def report_summary(report):
    text = {'ready': '服务已连接，已找到模型。点击“检测并应用”保存。',
            'model_missing': '当前服务未安装所选模型，请下载或更换。',
            'model_not_selected': '请选择模型。',
            'incompatible': '该模型不支持文本分析，请更换。',
            'needs_override': '资源可能不足，请在服务与推理参数中查看。',
            'service_error': '无法完成连接检查，请检查服务地址和运行状态。'}.get(report['status'], '状态未知，请重新检测。')
    return text + ('\n' + report['error'] if report.get('error') else '')


def report_text(report):
    host = report['client_hardware']
    lines = [f"桌面所在设备：{host.get('system') or '未知'} / {host.get('system_version') or '系统构建未知'} / {host.get('architecture') or '未知'}",
             f"内存 总量 {size(host.get('ram_total_bytes'))} / 当前可用 {size(host.get('ram_available_bytes'))}"]
    for gpu in host.get('gpus', []):
        lines.append(f"显卡 {gpu['name']}：总量 {size(gpu.get('total_bytes'))} / 可用 {size(gpu.get('free_bytes'))}")
    if not host.get('gpus'):
        lines.append('显卡及显存：未知')
    lines += [f"推理可执行文件：{host.get('ollama_executable') or '未找到（服务仍可能独立运行）'}",
              f"目标服务：{'远程；硬件未知，本机数据不适用' if report['service_scope'] == 'remote' else '本机；尚未完成运行资源验证'}",
              '服务状态：' + {'ready': '已连接，模型存在；可继续试跑', 'model_missing': '服务可连接，但缺少所选模型',
                            'model_not_selected': '请选择或输入已有模型', 'incompatible': '已知不兼容',
                            'needs_override': '存在资源风险，需要调整或明确手动覆盖',
                            'service_error': '无法完成服务检查'}.get(report['status'], '未知')]
    if report.get('service'):
        lines.append('服务版本：' + report['service']['version'])
        lines.append('已有模型：' + ('、'.join(report['service']['available_models']) or '无'))
        backend = report.get('backend', {})
        lines.append('后端：Ollama；已观察到的驻留 runner：' + ('、'.join(backend.get('resident_runners', [])) or '未知'))
        lines.append('实际 GPU 后端类型：未知（显卡驱动存在不等于 CUDA/其他后端已运行）')
    estimate = report.get('estimate')
    if report.get('candidate_evidence'):
        quality = report['candidate_evidence']['quality']
        lines.append('筛选证据：' + ('有旧实验失败记录，详见所选版本证据。' if quality['status'] == 'not_passed'
                                   else '尚无本产品的筛选质量实测。'))
    if estimate:
        for key, label in (('weights_bytes_range', '权重运行估算'), ('runtime_buffers_bytes_range', '运行缓存规划余量'),
                           ('total_bytes_range', '总运行需求估算')):
            values = estimate[key]
            lines.append(label + '：' + ('～'.join(size(x) for x in values) if values else '未知'))
        lines.append(f"上下文缓存估算：{size(estimate['context_cache_bytes'])}；并发假设 {estimate['concurrency_assumption']}")
        lines.append(estimate['unknown_reason'] or estimate['assumptions'])
    lines += report.get('warnings', []) + [report.get('error', ''), report['threshold_warning']]
    return '\n'.join(filter(None, lines))


def trial_text(report):
    lines = [f"试跑状态：{'完成结构校验与评分' if report['status'] == 'complete' else '失败'}",
             f"实际分析耗时：{report['elapsed_s']:.3f} 秒（含请求和客户端校验）",
             '服务端硬件：' + ('未知；没有使用本机硬件推断远程占用' if report['service_scope'] == 'remote' else '见已完成采样')]
    rows = report.get('resource_samples', [])
    model = report['parameters']['model']
    residency = [m.get('size_vram') for row in rows for m in (row.get('service_residency') or {}).get('models', [])
                 if m.get('name') == model and type(m.get('size_vram')) is int]
    used = [g['used_bytes'] for row in rows for g in (row.get('host') or {}).get('gpus', [])
            if g.get('used_bytes') is not None]
    available_ram = [(row.get('host') or {}).get('ram_available_bytes') for row in rows
                     if (row.get('host') or {}).get('ram_available_bytes') is not None]
    lines.append('本机可用 RAM 采样最小值（受所有程序影响）：' + size(min(available_ram) if available_ram else None))
    lines.append('服务报告模型 GPU 驻留采样最大值：' + size(max(residency) if residency else None))
    lines.append('本机整张 GPU 使用量采样最大值（含其他程序）：' + size(max(used) if used else None))
    lines.append('模型独占 RAM / CPU 利用率：未知；未采集到对应进程级数据')
    lines.extend([report.get('error', ''), report['resource_note'], '一次试跑不证明筛选质量，不校准阈值；完整原文与依据已保存到独立记录。'])
    return '\n'.join(filter(None, lines))


class SetupPanel(ctk.CTkFrame):
    """Unified, embeddable AI service & model management panel."""

    def __init__(self, master, config, records_root, runtime, on_apply, *, on_model_display_change=None, on_change=None):
        super().__init__(master, fg_color="transparent")
        self.config = copy.deepcopy(config)
        self.runtime = runtime
        self.on_apply = on_apply
        self.on_model_display_change = on_model_display_change
        self.on_change = on_change
        self.records_root = Path(records_root) / uuid.uuid4().hex
        self.events, self.stopped = queue.Queue(), threading.Event()
        self.worker = None
        self.pull = None
        self.closing = False
        self.report = None
        self.report_key = None
        self.job_data = None
        self.trial_context = None
        self.controls = []
        self.installed_models = None
        self.option_names = {}
        self._apply_when_ready = False
        self._summary_text = ''
        self._detail_text = None
        self._suspend_traces = False

        # --- Card 1: 模型选择与服务操作 ---
        model_card = card(self)
        top = ctk.CTkFrame(model_card, fg_color="transparent")
        top.pack(fill="x", padx=18, pady=(14, 4))
        ctk.CTkLabel(top, text="模型选择", font=ctk.CTkFont(size=FS_TITLE, weight="bold"),
                     text_color=TEXT).pack(side="left")
        ctk.CTkLabel(top, text="仅 AI 投递需要，普通投递无需配置",
                     font=ctk.CTkFont(size=FS_CAPTION), text_color=MUTED).pack(side="right")

        steps_label = ctk.CTkLabel(
            model_card,
            text="使用步骤：① 选择模型 → ② 若未安装可点击“下载此模型” → ③ 点击“检测并应用”，完成后切回“投递任务”即可。",
            font=ctk.CTkFont(size=FS_CAPTION), text_color=MUTED, anchor="w", justify="left", wraplength=760,
        )
        steps_label.pack(fill="x", padx=18, pady=(0, 8))
        bind_dynamic_wrap(steps_label, model_card, pad=36)

        # Keep search_query var for programmatic filtering/tests without cluttering the UI.
        self.search_query = tk.StringVar(master=self)

        self.model_menu = ctk.CTkOptionMenu(
            model_card, values=['请选择模型'], command=self._select_model, height=36,
            fg_color=SURFACE, button_color="#E6ECF5", button_hover_color="#D5DDEB",
            text_color=TEXT, dropdown_fg_color=WHITE, dropdown_text_color=TEXT)
        self.model_menu.pack(fill='x', padx=18, pady=(0, 10))
        self.controls.append(self.model_menu)

        buttons = ctk.CTkFrame(model_card, fg_color='transparent')
        buttons.pack(fill='x', padx=18, pady=(0, 8))
        primary = primary_button(buttons, text='检测并应用', height=34, width=120, corner_radius=8,
                                 command=self.use_selected)
        primary.pack(side='left', padx=(0, 8))
        self.controls.append(primary)
        dl_btn = secondary_button(buttons, text='下载此模型', height=34, width=110, corner_radius=8,
                                  command=self.download)
        dl_btn.pack(side='left', padx=(0, 8))
        self.controls.append(dl_btn)
        self.cancel_btn = danger_button(buttons, text='取消当前操作', height=34, width=108, corner_radius=8,
                                        command=self.cancel)

        self.evidence = ctk.CTkLabel(model_card, text='', text_color=MUTED, font=ctk.CTkFont(size=FS_CAPTION),
                                     wraplength=760, justify='left', anchor='w')
        self.evidence.pack(fill='x', padx=18, pady=(0, 12))
        bind_dynamic_wrap(self.evidence, model_card, pad=36)

        # --- Card 2: 服务与推理参数（唯一高级设置入口） + 试跑 ---
        params_card = card(self)
        self.advanced_open = False
        self.advanced_button = ctk.CTkButton(
            params_card, text='服务与推理参数 / 模型试跑  ▸', height=36, anchor='w',
            fg_color="transparent", hover_color="#EBF0F9", text_color=TEXT,
            font=ctk.CTkFont(size=14, weight="bold"), command=self.toggle_advanced)
        self.advanced_button.pack(fill='x', padx=12, pady=6)

        self.advanced = ctk.CTkFrame(params_card, fg_color='transparent')
        self.fields = {
            key: tk.StringVar(
                master=self,
                value=str(config['setup'][key] if key == 'estimated_concurrency' else config['analysis'][key]),
            )
            for key in ('base_url', 'model', 'num_ctx', 'num_predict', 'timeout', 'check_limit', 'estimated_concurrency')
        }
        self.think = tk.StringVar(master=self, value=THINK_TO_LABEL[config['analysis']['think']])

        loc_row = ctk.CTkFrame(self.advanced, fg_color='transparent')
        loc_row.pack(fill='x', pady=(2, 6))
        ctk.CTkLabel(loc_row, text='服务位置', width=150, anchor='w', text_color=MUTED).pack(side='left')
        self.location = tk.StringVar(master=self, value='远程' if service_scope(
            config['analysis']['base_url'], config['setup']['service_location']) == 'remote' else '本机')
        menu = ctk.CTkOptionMenu(loc_row, variable=self.location, values=['本机', '远程'], width=110, height=32,
                                 fg_color="#F2F5FA", button_color="#E6ECF5", button_hover_color="#D5DDEB",
                                 text_color=TEXT, dropdown_fg_color=WHITE, dropdown_text_color=TEXT)
        menu.pack(side='left', padx=(0, 12))
        self.controls.append(menu)
        ctk.CTkLabel(loc_row, text='本机使用此电脑的 Ollama；远程使用另一台设备的 Ollama。',
                     text_color=MUTED, font=ctk.CTkFont(size=12)).pack(side='left')

        for key, label in (('base_url', 'Ollama 服务地址'),
                           ('model', '手动指定模型'),
                           ('timeout', '请求超时（秒）'),
                           ('num_ctx', '上下文长度（token）'),
                           ('num_predict', '最大输出（token）'),
                           ('estimated_concurrency', '预计同时运行数')):
            row = ctk.CTkFrame(self.advanced, fg_color='transparent')
            row.pack(fill='x', pady=3)
            ctk.CTkLabel(row, text=label, width=150, anchor='w', text_color=MUTED).pack(side='left')
            entry = ctk.CTkEntry(row, textvariable=self.fields[key], height=32,
                                 border_color=BORDER, fg_color=WHITE, text_color=TEXT)
            entry.pack(side='left', fill='x', expand=True)
            entry.bind('<Return>', lambda _e: (self.winfo_toplevel().focus_set(), self._notify_change()))
            self.controls.append(entry)

        think_row = ctk.CTkFrame(self.advanced, fg_color='transparent')
        think_row.pack(fill='x', pady=(4, 6))
        ctk.CTkLabel(think_row, text='模型思考模式', width=150, anchor='w', text_color=MUTED).pack(side='left')
        think_menu = ctk.CTkOptionMenu(think_row, variable=self.think, values=['关闭', '开启', '模型默认'],
                                       width=130, height=32, fg_color="#F2F5FA", button_color="#E6ECF5",
                                       button_hover_color="#D5DDEB", text_color=TEXT,
                                       dropdown_fg_color=WHITE, dropdown_text_color=TEXT)
        think_menu.pack(side='left', padx=(0, 14))
        self.controls.append(think_menu)

        self.override = tk.BooleanVar(master=self, value=config['setup']['manual_override'])
        override_cb = ctk.CTkCheckBox(think_row, text='资源可能不足时仍尝试使用', variable=self.override,
                                      text_color=TEXT, checkbox_width=19, checkbox_height=19, fg_color=ACCENT)
        override_cb.pack(side='left')
        self.controls.append(override_cb)

        ctk.CTkLabel(self.advanced, text='单条规则默认分值为 0、50、100。更换模型或岗位预期后，请重新验证通过分数。',
                     text_color=MUTED, font=ctk.CTkFont(size=12), anchor='w', justify='left').pack(fill='x', pady=(4, 8))

        service_buttons = ctk.CTkFrame(self.advanced, fg_color='transparent')
        service_buttons.pack(fill='x', pady=(0, 8))
        ctk.CTkLabel(service_buttons, text='服务', width=58, anchor='w',
                     text_color=MUTED, font=ctk.CTkFont(size=FS_CAPTION)).pack(side='left', padx=(0, 6))
        for label, action in (('刷新已有模型', self.refresh_models), ('启动本机服务', self.start_local),
                              ('检测详情', self.inspect), ('安装说明', self.install_help)):
            button = secondary_button(service_buttons, text=label, height=30, corner_radius=8, command=action)
            button.pack(side='left', padx=(0, 6))
            self.controls.append(button)

        ctk.CTkLabel(self.advanced, text='模型试跑（粘贴完整岗位详情或导入文件；远程测试会发送到所填服务）',
                     text_color=TEXT, font=ctk.CTkFont(size=FS_BODY, weight='bold'), anchor='w').pack(fill='x', pady=(4, 4))
        self.jd = ctk.CTkTextbox(self.advanced, height=100, border_width=1, border_color=BORDER,
                                 fg_color=WHITE, text_color=TEXT, wrap='word')
        self.jd.pack(fill='x', pady=(0, 6))
        bind_textbox_scroll(self.jd)
        self.controls.append(self.jd)

        trial_buttons = ctk.CTkFrame(self.advanced, fg_color='transparent')
        trial_buttons.pack(fill='x', pady=(0, 6))
        ctk.CTkLabel(trial_buttons, text='模型试跑', width=58, anchor='w',
                     text_color=MUTED, font=ctk.CTkFont(size=FS_CAPTION)).pack(side='left', padx=(0, 6))
        for label, action in (('导入岗位详情', self.import_jd), ('测试模型', self.trial)):
            button = secondary_button(trial_buttons, text=label, height=30, corner_radius=8, command=action)
            button.pack(side='left', padx=(0, 6))
            self.controls.append(button)

        # --- Card 3: 检测与运行输出 ---
        out_card = card(self)
        ctk.CTkLabel(out_card, text="检测与操作日志", font=ctk.CTkFont(size=FS_INPUT, weight="bold"),
                     text_color=TEXT).pack(anchor="w", padx=18, pady=(12, 6))
        self.output = ctk.CTkTextbox(out_card, height=130, font=ctk.CTkFont(size=FS_BODY),
                                     text_color=TEXT, fg_color=LOG_BG, corner_radius=9, wrap='word')
        self.output.pack(fill='x', padx=18, pady=(0, 14))
        bind_textbox_scroll(self.output)

        self.search_query.trace_add('write', lambda *_: self.render_models())
        self._service_address = self.fields['base_url'].get().strip()
        self._model_name = self.fields['model'].get().strip()
        self.fields['base_url'].trace_add('write', self._service_changed)
        self.fields['model'].trace_add('write', self._model_changed)
        for key in ('num_ctx', 'num_predict', 'timeout', 'estimated_concurrency'):
            self.fields[key].trace_add('write', self._notify_change)
        self.think.trace_add('write', self._notify_change)
        self.location.trace_add('write', self._notify_change)
        self.override.trace_add('write', self._notify_change)
        self.render_models()
        self._model_changed()
        self.show('请选择模型后点击“检测并应用”；未安装时可点击“下载此模型”，不会自动下载。')
        self._poll_id = self.after(80, self.poll)

    def _notify_change(self, *_):
        if not self._suspend_traces and self.on_change is not None:
            self.on_change()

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
            raise ValueError('预计同时运行数必须是整数') from exc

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
        self._model_changed()

    def show(self, text, detail=None):
        self._summary_text, self._detail_text = text, detail
        self.output.configure(state='normal')
        self.output.delete('1.0', 'end')
        self.output.insert('1.0', detail if self.advanced_open and detail else text)
        self.output.configure(state='disabled')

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
        self.report = self.report_key = self.trial_context = None
        self._apply_when_ready = False
        self.render_models()
        self.evidence.configure(text='服务地址已更改；安装状态待检测，请刷新已有模型。')
        self.show('服务地址已更改，旧列表和检测结果已失效；请刷新已有模型，再检测或使用所选模型。')
        if self.on_model_display_change is not None:
            self.on_model_display_change()
        self._notify_change()

    def render_models(self):
        names = list(dict.fromkeys((self.installed_models or []) + [x['name'] for x in CANDIDATES]))
        selected = self.fields['model'].get().strip() if hasattr(self, 'fields') else ''
        if selected and selected not in names:
            names.append(selected)
        query = self.search_query.get().strip().casefold()
        size_query = re.compile(r'(?<![\d.])' + re.escape(query) + r'(?![\d.])') if re.fullmatch(r'\d+(?:\.\d+)?b', query) else None
        self.option_names = {}
        for name in names:
            item = candidate(name)
            friendly = MODEL_LABELS.get(name, name)
            searchable = (friendly + ' ' + name).casefold()
            if query and not (size_query.search(searchable) if size_query else query in searchable):
                continue
            installed = self.installed_models is not None and name in self.installed_models
            state = '已安装' if installed else '安装状态待检测' if self.installed_models is None else '可下载' if item else '未在服务中发现'
            label = friendly + ' · ' + state
            self.option_names[label] = name
        labels = list(self.option_names)
        self.model_menu.configure(values=labels or ['没有匹配的模型'])
        chosen = next((label for label, name in self.option_names.items() if name == selected), None)
        self.model_menu.set(chosen or '请选择模型' if labels else '没有匹配的模型')

    def _select_model(self, label):
        name = self.option_names.get(label)
        if name:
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
            self.show('模型已更改，请重新检测；旧试跑不适用于当前模型，阈值需要重新验证。')
            if self.on_model_display_change is not None:
                self.on_model_display_change()
        item = candidate(name)
        if item:
            lines = [f"{name} · {item['quantization']} · 下载大小 {size(item['download_bytes'])}（非运行内存）"]
            if item['speed']['status'] == 'measured':
                lines += [f"运行证据：旧电脑可运行；短 JD 中位数 {item['speed']['short_jd_median_seconds']} 秒。",
                          f"适用设备：{item['speed']['device']['cpu']} / {item['speed']['device']['gpu']}；不代表你的设备。",
                          '质量证据：旧实验存在引用/判断失败，当前仅岗位预期流程尚未完成质量验证。',
                          '记录来源：' + item['quality']['source']]
            else:
                lines += ['运行 / 速度 / 筛选质量：均未实测；目录只核对了官方版本元数据。',
                          '适用设备：未知，请在目标服务检测；小模型不等于能稳定完成筛选。']
            self.evidence.configure(text='\n'.join(lines))
        elif name:
            self.evidence.configure(text=f'{name}：自定义模型；安装状态以当前服务检测为准，资源与筛选质量尚未验证。')
        else:
            self.evidence.configure(text='尚未选择模型，请从列表选择；不会自动下载。')
        self.render_models()

    def toggle_advanced(self):
        self.advanced_open = not self.advanced_open
        if self.advanced_open:
            self.advanced.pack(fill='x', padx=18, pady=(0, 14))
        else:
            self.advanced.pack_forget()
        self.advanced_button.configure(
            text='服务与推理参数 / 模型试跑  ▾' if self.advanced_open else '服务与推理参数 / 模型试跑  ▸')

    def set_controls_enabled(self, enabled):
        state = 'normal' if enabled and not (self.worker and self.worker.is_alive()) else 'disabled'
        for control in self.controls:
            control.configure(state=state)

    def refresh_models(self):
        try:
            cfg = self.current()
            self.launch('models', lambda records: available_model_names(cfg), cfg)
        except ValueError as exc:
            self.show(str(exc))

    def start_local(self):
        try:
            cfg = self.current()
            self.launch('start', lambda records: start_existing_local_service(cfg), cfg)
        except ValueError as exc:
            self.show(str(exc))

    def use_selected(self):
        self.inspect(apply=True)

    def launch(self, kind, function, cfg):
        if self.worker and self.worker.is_alive():
            return
        if self.runtime.pending is not None and self.runtime.pending.is_alive():
            self.show('上次模型客户端请求尚未退出，请稍后再试；停止等待不代表服务器已停止推理。')
            return
        self.stopped = threading.Event()
        if kind != 'inspect':
            self._apply_when_ready = False
        self.report = None
        self.report_key = None
        for control in self.controls:
            control.configure(state='disabled')
        self.cancel_btn.pack(side='right')
        self.show('正在处理；取消只保证客户端放弃结果，不代表服务端立即停止。')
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

    def inspect(self, *, apply=False):
        self._apply_when_ready = apply
        try:
            cfg = self.current()
            self.launch('inspect', lambda records: inspect_service(cfg), cfg)
        except ValueError as exc:
            self.show(str(exc))

    def download(self):
        try:
            cfg = self.current()
            preview = download_preview(cfg)
        except ValueError as exc:
            self.show(str(exc))
            return
        text = (f"模型：{preview['model']}\n量化：{preview['quantization']}\n"
                f"记录版本大小：{preview['bytes']:,} 字节（{size(preview['bytes'])}）\n摘要：{preview['expected_digest']}\n"
                f"目标：{preview['service']}（{preview['scope']}）\n原因：{preview['reason']}\n"
                f"{preview['storage']}\n{preview['residuals']}\n开始下载？")
        if not messagebox.askyesno('确认所选版本与下载大小', text, parent=self.winfo_toplevel()):
            return

        def download_task(records):
            events = self.events
            self.pull = ModelPull(cfg, preview, records, lambda event: events.put(('progress', '', '', event)),
                                  runtime=self.runtime)
            if self.stopped.is_set():
                self.pull.cancel()
            self.pull.run(user_requested=True)
            return inspect_service(cfg)

        self.launch('download', download_task, cfg)

    def import_jd(self):
        path = filedialog.askopenfilename(parent=self.winfo_toplevel(), filetypes=[('保存的 JD', '*.json *.txt')])
        if not path:
            return
        try:
            file = Path(path)
            if file.stat().st_size > 2 * 1048576:
                raise ValueError('JD 文件超过 2MiB，未截断或导入')
            text = file.read_text(encoding='utf-8-sig')
            if file.suffix.lower() == '.json':
                from ..analysis.contracts import saved_job
                self.job_data = saved_job(json.loads(text))
                text = self.job_data['jd']
            else:
                self.job_data = None
            self.jd.delete('1.0', 'end')
            self.jd.insert('1.0', text)
        except (OSError, ValueError, AnalysisError) as exc:
            self.show(str(exc))

    def trial(self):
        try:
            cfg = self.current()
            body = self.jd.get('1.0', 'end-1c')
            job = copy.deepcopy(self.job_data) if self.job_data and self.job_data['jd'] == body else {'id': 'setup-trial', 'jd': body}

            def run(records):
                check = inspect_service(cfg)
                if not check['ready']:
                    raise ValueError(report_text(check))
                return trial_job(cfg, job, records, self.stopped, runtime=self.runtime)

            self.launch('trial', run, cfg)
        except ValueError as exc:
            self.show(str(exc))

    def apply(self):
        try:
            cfg = self.current()
            if not self.report or not self.report.get('ready') or readiness_key(cfg) != self.report_key:
                raise ValueError('请先检测当前服务与模型；缺失模型不能通过手动覆盖变为可用')
            cfg['setup']['welcome_seen'] = True
            if self.trial_context:
                cfg['setup']['last_trial_context'] = self.trial_context
            self.on_apply(cfg, self.report_key)
            if self.winfo_exists():
                self.show('模型检测通过并已保存，可切换到“投递任务”开始 AI 投递。\n\n' + report_text(self.report))
        except (OSError, ValueError) as exc:
            self.show(str(exc))

    def install_help(self):
        self.show('桌面 EXE 不内嵌模型权重。已有 Ollama 可直接填写地址；缺少服务时需先安装官方 Ollama（https://ollama.com/download）。\n'
                  f'项目便携目录：{portable_root()}\n'
                  '已有 Windows 便携运行时可手动执行 local-ai/Ollama/Start-Ollama.ps1。该脚本不下载运行时。\n'
                  '本机服务启动前将 OLLAMA_MODELS 指向 local-ai/OllamaModels；已运行服务的目录由该服务管理，客户端不能强行改写。\n'
                  '下载由所填服务执行，远程服务的模型保存在远程。取消或失败后缓存可能保留，由服务端管理；不删除共享 blobs。\n'
                  '新系统的运行时安装、服务权限或网络问题请查 docs/model-setup.md；本引导不修改驱动或自动换模型。')

    def cancel(self):
        self.stopped.set()
        if self.pull:
            self.pull.cancel()
        self.show('已请求取消；等待客户端退出。服务端是否停止及残留缓存状态未知。')

    def shutdown(self):
        self.closing = True
        self.cancel()
        if self._poll_id is not None:
            try:
                self.after_cancel(self._poll_id)
            except tk.TclError:
                pass
            self._poll_id = None

    def poll(self):
        if not self.winfo_exists():
            return
        try:
            while True:
                status, kind, key, value = self.events.get_nowait()
                if status == 'progress':
                    if not self.stopped.is_set():
                        status_text = value.get('status', '未知')
                        if status_text == 'success':
                            status_text = '服务状态流结束，仍需核对最终摘要'
                        self.show(f"下载状态：{status_text}\n当前层：{value.get('completed', '未知')} / {value.get('total', '未知')} 字节")
                    continue
                for control in self.controls:
                    control.configure(state='normal')
                self.cancel_btn.pack_forget()
                self.pull = None
                try:
                    current_key = readiness_key(self.current())
                except ValueError:
                    current_key = None
                if self.stopped.is_set():
                    self.show('操作已取消，迟到结果未启用 AI。服务端缓存可能保留；可重新检测或主动重试同一模型。')
                elif key != current_key:
                    self.show('设置已变化，旧操作结果已丢弃；请刷新已有模型或重新检测。')
                elif status == 'error':
                    self.show(value + '\n未自动重试、未换模型、未启用 AI。下载残留由服务端管理。')
                elif kind in ('models', 'start'):
                    self.installed_models = value
                    self.render_models()
                    self.show('已读取模型列表，请选择后点击“检测并应用”。缺少模型时可主动下载；不会自动切换模型。')
                elif kind == 'trial':
                    self.show(trial_text(value))
                    self.trial_context = value.get('trial_context')
                else:
                    self.report, self.report_key = value, key
                    names = (value.get('service') or {}).get('available_models')
                    if isinstance(names, list) and all(isinstance(name, str) and name.strip() for name in names):
                        self.installed_models = list(dict.fromkeys(names))
                        self.render_models()
                    self.show(report_text(value))
                    if self._apply_when_ready and value.get('ready'):
                        self._apply_when_ready = False
                        self.apply()
                        if not self.winfo_exists():
                            return
        except queue.Empty:
            pass
        if not self.closing and self.winfo_exists():
            self._poll_id = self.after(80, self.poll)


class SetupDialog(ctk.CTkToplevel):
    """Standalone modal wrapper around SetupPanel (kept for backward compatibility)."""

    def __init__(self, master, config, records_root, runtime, on_apply):
        super().__init__(master, fg_color=BG)
        self.title('选择 AI 模型')
        self.geometry('860x700')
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
