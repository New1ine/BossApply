"""PySide6 embedded AI model & service panel, plus standalone SetupDialog wrapper.
Workers do I/O; Qt main thread only renders queued results.
"""
import copy
import json
import os
from pathlib import Path
import queue
import sys
import threading
import uuid

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QProgressBar, QScrollArea, QVBoxLayout, QWidget,
)

from .config import normalize_setup
from .service import (
    ModelPull, available_model_names, delete_model, download_preview_by_name,
    inspect_service, model_config, service_scope, start_existing_local_service,
)
from ..analysis.contracts import AnalysisError
from ..analysis.desktop import digest
from ..analysis.prompts import default_ai_prompts, user_prompts_path
from ..analysis.settings import normalize_analysis
from ..app_log import log_error, log_info
from ..diagnostics import Records
from ..theme import (
    DANGER, MUTED, SUCCESS_TEXT, StatusBadge, make_button, make_card, make_divider,
)

THINK_TO_LABEL = {False: '关闭', True: '开启', None: '模型默认'}
LABEL_TO_THINK = {v: k for k, v in THINK_TO_LABEL.items()}

# 4 curated tiers shown in fixed order; other installed/custom models appear at the tail.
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


def _friendly_error(text: str) -> str:
    msg = str(text or '')
    if 'resolves to non-public 198.18.' in msg or 'redirect target not allowed' in msg:
        return '下载被代理 TUN / Fake-IP 拦截，请关闭 TUN 模式或改用系统代理后重试'
    return msg.splitlines()[0] if msg else ''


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
        f"目标服务：{'远程；硬件未知，本机数据不适用' if report['service_scope'] == 'remote' else '本机'}",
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
    lines += report.get('warnings', []) + [report.get('error', '')]
    return '\n'.join(filter(None, lines))


class SetupPanel(QWidget):
    """Compact AI model & service settings card embedded in the Settings page."""

    def __init__(self, parent, config, records_root, runtime, on_apply, *,
                 on_model_display_change=None, on_change=None, on_service_status=None):
        super().__init__(parent)
        self.config = copy.deepcopy(config)
        self.runtime = runtime
        self.on_apply = on_apply
        self.on_model_display_change = on_model_display_change
        self.on_change = on_change
        self.on_service_status = on_service_status
        self.records_root = Path(records_root) / uuid.uuid4().hex
        self.events: queue.Queue = queue.Queue()
        self.stopped = threading.Event()
        self.worker = None
        self.pull = None
        self.closing = False
        self.report = None
        self.report_key = None
        self.trial_context = None
        self.controls: list[QWidget] = []
        self.installed_models: list[str] | None = None
        self.option_names: dict[str, str] = {}
        self.service_connected: bool | None = None
        self._apply_when_ready = False
        self._suspend_signals = False
        self._last_message = ''
        self._user_picked_model = False
        self._external_locked = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # --- Card: AI 模型 ---
        model_card = make_card(self)
        outer.addWidget(model_card)
        card_layout = QVBoxLayout(model_card)
        card_layout.setContentsMargins(18, 14, 18, 14)
        card_layout.setSpacing(10)

        # Row 1: Title + Ollama service status + Start local button
        top = QHBoxLayout()
        top.setSpacing(8)
        title = QLabel("AI 模型")
        title.setProperty("role", "title")
        top.addWidget(title)
        top.addStretch(1)

        self.service_dot = QLabel("●")
        self.service_dot.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        top.addWidget(self.service_dot)
        self.service_status_label = QLabel("Ollama 未检测")
        self.service_status_label.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
        top.addWidget(self.service_status_label)

        self.start_local_btn = make_button("启动服务", "secondary", height=26, width=78, on_click=self.start_local)
        self.start_local_btn.hide()
        top.addWidget(self.start_local_btn)
        self.controls.append(self.start_local_btn)
        card_layout.addLayout(top)

        # Row 2: Model dropdown + status badge + Download / Uninstall / Cancel
        model_row = QHBoxLayout()
        model_row.setSpacing(8)
        self.model_menu = QComboBox()
        self.model_menu.setFixedHeight(34)
        self.model_menu.currentTextChanged.connect(self._select_model)
        model_row.addWidget(self.model_menu, 1)
        self.controls.append(self.model_menu)

        self.install_badge = StatusBadge("待检测", "neutral")
        self.install_badge.setFixedHeight(28)
        model_row.addWidget(self.install_badge)

        self.download_btn = make_button("下载", "primary", height=32, width=68, on_click=self.download)
        self.download_btn.hide()
        model_row.addWidget(self.download_btn)
        self.controls.append(self.download_btn)

        self.delete_btn = make_button("卸载", "danger", height=32, width=68, on_click=self.uninstall_model)
        self.delete_btn.hide()
        model_row.addWidget(self.delete_btn)
        self.controls.append(self.delete_btn)

        self.cancel_btn = make_button("取消", "danger", height=32, width=68, on_click=self.cancel)
        self.cancel_btn.hide()
        model_row.addWidget(self.cancel_btn)
        card_layout.addLayout(model_row)

        # Download progress row (hidden unless downloading)
        self.progress_row = QWidget()
        prog_layout = QHBoxLayout(self.progress_row)
        prog_layout.setContentsMargins(0, 0, 0, 0)
        prog_layout.setSpacing(8)
        self.download_bar = QProgressBar()
        self.download_bar.setRange(0, 100)
        self.download_bar.setValue(0)
        self.download_bar.setTextVisible(False)
        prog_layout.addWidget(self.download_bar, 1)
        self.download_pct = QLabel("0%")
        self.download_pct.setFixedWidth(40)
        self.download_pct.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.download_pct.setProperty("role", "muted")
        prog_layout.addWidget(self.download_pct)
        self.progress_row.hide()
        card_layout.addWidget(self.progress_row)

        # Single-line red error label (hidden unless error)
        self.error_label = QLabel("")
        self.error_label.setStyleSheet(f"color: {DANGER}; font-size: 12px;")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        card_layout.addWidget(self.error_label)

        # Row 3: Prompt customization + Advanced toggle
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.prompt_btn = make_button("编辑提示词", "secondary", height=28, width=88, on_click=self.open_prompts_file)
        footer.addWidget(self.prompt_btn)
        self.controls.append(self.prompt_btn)

        self.prompt_badge = StatusBadge("已自定义", "accent")
        self.prompt_badge.setFixedHeight(24)
        self.prompt_badge.hide()
        footer.addWidget(self.prompt_badge)

        self.prompt_reset_btn = make_button("恢复默认", "neutral", height=28, width=74, on_click=self.reset_prompts_file)
        self.prompt_reset_btn.hide()
        footer.addWidget(self.prompt_reset_btn)
        self.controls.append(self.prompt_reset_btn)

        footer.addStretch(1)
        self.advanced_open = False
        self.advanced_button = make_button("高级参数  ▸", "ghost", height=28, on_click=self.toggle_advanced)
        footer.addWidget(self.advanced_button)
        card_layout.addLayout(footer)
        self._refresh_prompt_badge()

        # --- Collapsible Advanced Parameters ---
        self.advanced = QWidget()
        adv_layout = QVBoxLayout(self.advanced)
        adv_layout.setContentsMargins(0, 4, 0, 0)
        adv_layout.setSpacing(8)
        adv_layout.addWidget(make_divider())

        self.fields: dict[str, QLineEdit] = {}
        self._check_limit_value = str(config['analysis']['check_limit'])

        for key, label, placeholder in (
            ('model', '模型名', '如 qwen2.5:7b-instruct-q4_K_M'),
            ('base_url', '服务地址', 'http://127.0.0.1:11434'),
        ):
            row = QHBoxLayout()
            row.setSpacing(8)
            lbl = QLabel(label)
            lbl.setFixedWidth(84)
            lbl.setProperty("role", "muted")
            row.addWidget(lbl)
            edit = QLineEdit(str(config['analysis'][key]))
            edit.setPlaceholderText(placeholder)
            edit.setFixedHeight(30)
            row.addWidget(edit, 1)
            adv_layout.addLayout(row)
            self.fields[key] = edit
            self.controls.append(edit)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        for idx, (key, label) in enumerate((
            ('timeout', '超时（秒）'), ('num_ctx', '上下文长度'),
            ('num_predict', '最大输出'), ('estimated_concurrency', '并发数'),
        )):
            raw = config['setup'][key] if key == 'estimated_concurrency' else config['analysis'][key]
            cell = QHBoxLayout()
            cell.setSpacing(8)
            lbl = QLabel(label)
            lbl.setFixedWidth(84)
            lbl.setProperty("role", "muted")
            cell.addWidget(lbl)
            edit = QLineEdit(str(raw))
            edit.setFixedHeight(30)
            cell.addWidget(edit, 1)
            grid.addLayout(cell, idx // 2, idx % 2)
            self.fields[key] = edit
            self.controls.append(edit)
        adv_layout.addLayout(grid)

        opt_row = QHBoxLayout()
        opt_row.setSpacing(10)
        loc_lbl = QLabel("服务位置")
        loc_lbl.setProperty("role", "muted")
        opt_row.addWidget(loc_lbl)
        self.location = QComboBox()
        self.location.addItems(['本机', '远程'])
        self.location.setFixedSize(84, 30)
        self.location.setCurrentText('远程' if service_scope(
            config['analysis']['base_url'], config['setup']['service_location']) == 'remote' else '本机')
        opt_row.addWidget(self.location)
        self.controls.append(self.location)

        think_lbl = QLabel("思考模式")
        think_lbl.setProperty("role", "muted")
        opt_row.addWidget(think_lbl)
        self.think = QComboBox()
        self.think.addItems(['关闭', '开启', '模型默认'])
        self.think.setFixedSize(96, 30)
        self.think.setCurrentText(THINK_TO_LABEL[config['analysis']['think']])
        opt_row.addWidget(self.think)
        self.controls.append(self.think)

        self.override = QCheckBox("资源不足仍运行")
        self.override.setChecked(bool(config['setup']['manual_override']))
        opt_row.addWidget(self.override)
        self.controls.append(self.override)
        opt_row.addStretch(1)
        adv_layout.addLayout(opt_row)

        self.advanced.hide()
        card_layout.addWidget(self.advanced)

        # Wire signals
        self._service_address = self.fields['base_url'].text().strip()
        self._model_name = self.fields['model'].text().strip()
        self.fields['base_url'].textChanged.connect(self._service_changed)
        self.fields['model'].textChanged.connect(self._model_changed)
        for key in ('timeout', 'num_ctx', 'num_predict', 'estimated_concurrency'):
            self.fields[key].textChanged.connect(self._param_changed)
        self.location.currentTextChanged.connect(self._param_changed)
        self.think.currentTextChanged.connect(self._param_changed)
        self.override.toggled.connect(self._param_changed)

        self._auto_inspect_timer = QTimer(self)
        self._auto_inspect_timer.setSingleShot(True)
        self._auto_inspect_timer.timeout.connect(self._run_auto_inspect)

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self.poll)
        self._poll_timer.start(80)

        self.render_models()
        self._update_install_badge()

    def model_text(self) -> str:
        return self.fields['model'].text().strip()

    def _notify_change(self, *_):
        if not self._suspend_signals and self.on_change is not None:
            self.on_change()

    def _param_changed(self, *_):
        if self._suspend_signals:
            return
        self._notify_change()
        self._schedule_auto_inspect()

    def _schedule_auto_inspect(self):
        if self.closing or self._suspend_signals:
            return
        self._auto_inspect_timer.start(800)

    def _run_auto_inspect(self):
        if self.closing or self._external_locked or (self.worker and self.worker.is_alive()):
            return
        if self.service_connected is not None:
            self.inspect(apply=True, silent=True)

    def _refresh_prompt_badge(self):
        custom = user_prompts_path().is_file()
        self.prompt_badge.setVisible(custom)
        self.prompt_reset_btn.setVisible(custom)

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
                QMessageBox.information(self.window(), '提示词文件', str(target))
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
        self.config = copy.deepcopy(config)

    def export_settings(self, cfg):
        for key in ('base_url', 'model', 'timeout', 'num_ctx', 'num_predict'):
            cfg['analysis'][key] = self.fields[key].text().strip()
        cfg['analysis']['check_limit'] = self._check_limit_value
        cfg['analysis']['think'] = LABEL_TO_THINK[self.think.currentText()]
        cfg['setup']['service_location'] = 'local' if self.location.currentText() == '本机' else 'remote'
        cfg['setup']['manual_override'] = bool(self.override.isChecked())
        raw_concurrency = self.fields['estimated_concurrency'].text().strip()
        try:
            cfg['setup']['estimated_concurrency'] = int(raw_concurrency)
        except ValueError as exc:
            raise ValueError('并发数必须是整数') from exc

    def load_settings(self, cfg):
        self._suspend_signals = True
        try:
            self.config = copy.deepcopy(cfg)
            for key in ('base_url', 'model', 'timeout', 'num_ctx', 'num_predict'):
                self.fields[key].setText(str(cfg['analysis'][key]))
            self._check_limit_value = str(cfg['analysis']['check_limit'])
            self.fields['estimated_concurrency'].setText(str(cfg['setup']['estimated_concurrency']))
            self.think.setCurrentText(THINK_TO_LABEL[cfg['analysis']['think']])
            self.location.setCurrentText('远程' if service_scope(
                cfg['analysis']['base_url'], cfg['setup']['service_location']) == 'remote' else '本机')
            self.override.setChecked(bool(cfg['setup']['manual_override']))
            self._service_address = self.fields['base_url'].text().strip()
            self._model_name = self.fields['model'].text().strip()
        finally:
            self._suspend_signals = False
        self.render_models()
        self._update_install_badge()

    def _clear_error(self):
        self.error_label.setText("")
        self.error_label.hide()

    def show(self, text, detail=None, *, is_error=False):
        self._last_message = text
        if is_error:
            log_error("%s", detail or text)
            self.error_label.setText(_friendly_error(text))
            self.error_label.show()
        else:
            log_info("%s", detail or text)
            self._clear_error()

    def _update_service_indicator(self):
        if self.service_connected is True:
            self.service_dot.setStyleSheet(f"color: {SUCCESS_TEXT}; font-size: 11px;")
            self.service_status_label.setText("Ollama 已连接")
            self.service_status_label.setStyleSheet(f"color: {SUCCESS_TEXT}; font-size: 12px;")
            self.start_local_btn.hide()
        elif self.service_connected is False:
            self.service_dot.setStyleSheet(f"color: {DANGER}; font-size: 11px;")
            self.service_status_label.setText("Ollama 未连接")
            self.service_status_label.setStyleSheet(f"color: {DANGER}; font-size: 12px;")
            self.start_local_btn.setVisible(self.location.currentText() == '本机')
        else:
            self.service_dot.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
            self.service_status_label.setText("Ollama 未检测")
            self.service_status_label.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
            self.start_local_btn.hide()
        if self.on_service_status is not None:
            self.on_service_status(self.service_connected, self.installed_models)

    def _update_install_badge(self):
        selected = self.model_text()
        busy = bool(self.worker and self.worker.is_alive())
        if not selected:
            self.install_badge.set_badge("未选择", "neutral")
            self.download_btn.hide()
            self.delete_btn.hide()
            return
        if self.installed_models is None:
            self.install_badge.set_badge("待检测", "neutral")
            self.delete_btn.hide()
            self.download_btn.setVisible(not busy)
            return
        installed = selected in self.installed_models or any(
            m == selected or m == f"{selected}:latest" for m in self.installed_models
        )
        if installed:
            self.install_badge.set_badge("已安装", "success")
            self.download_btn.hide()
            self.delete_btn.setVisible(not busy)
        else:
            self.install_badge.set_badge("未安装", "neutral")
            self.delete_btn.hide()
            self.download_btn.setVisible(not busy)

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
        if self._suspend_signals:
            return
        address = self.fields['base_url'].text().strip()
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
        selected = self.model_text()
        if selected and selected not in names:
            names.append(selected)
        self.option_names = {}
        for name in names:
            if name in CURATED_BY_NAME:
                tier, size_str = CURATED_BY_NAME[name]
                base = name.split(':', 1)[0].capitalize()
                label = f"{tier} · {base} · {size_str}"
            else:
                label = name
            self.option_names[label] = name
        labels = list(self.option_names)
        chosen = next((label for label, name in self.option_names.items() if name == selected), None)
        self.model_menu.blockSignals(True)
        try:
            self.model_menu.clear()
            self.model_menu.addItems(labels or ['请选择模型'])
            if chosen:
                self.model_menu.setCurrentText(chosen)
            else:
                self.model_menu.setCurrentIndex(0)
        finally:
            self.model_menu.blockSignals(False)

    def _select_model(self, label):
        name = self.option_names.get(label)
        if name:
            self._user_picked_model = True
            self.choose(name)

    def choose(self, name):
        self.fields['model'].setText(name)

    def _model_changed(self, *_):
        if self._suspend_signals:
            return
        name = self.model_text()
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
        self.advanced.setVisible(self.advanced_open)
        self.advanced_button.setText('高级参数  ▾' if self.advanced_open else '高级参数  ▸')

    def set_controls_enabled(self, enabled: bool):
        self._external_locked = not enabled
        active = enabled and not (self.worker and self.worker.is_alive())
        for control in self.controls:
            control.setEnabled(active)

    def ensure_checked(self):
        if self._external_locked or (self.worker and self.worker.is_alive()):
            return
        selected = self.model_text()
        needs_check = (
            self.service_connected is not True
            or not selected
            or (self.installed_models is not None and selected not in self.installed_models)
        )
        if needs_check:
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
            control.setEnabled(False)
        if kind == 'download':
            self.download_btn.hide()
            self.delete_btn.hide()
            self.cancel_btn.show()
            self.download_bar.setValue(0)
            self.download_pct.setText('0%')
            self.progress_row.show()
        elif not silent:
            self.download_btn.hide()
            self.delete_btn.hide()
            self.cancel_btn.show()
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
        if QMessageBox.question(self.window(), '下载模型', text) != QMessageBox.Yes:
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
        if QMessageBox.question(
            self.window(), '卸载模型',
            f'确定从 Ollama 卸载模型 {model}？\n\n卸载后如需再次使用需重新下载。',
        ) != QMessageBox.Yes:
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
        self._auto_inspect_timer.stop()
        self._poll_timer.stop()

    def _auto_mount_installed_model(self, installed):
        if not installed or self._user_picked_model:
            return
        current = self.model_text()
        if not current or current not in installed:
            self._suspend_signals = True
            try:
                self.fields['model'].setText(installed[0])
                self._model_name = installed[0]
            finally:
                self._suspend_signals = False
            self.render_models()
            if self.on_model_display_change is not None:
                self.on_model_display_change()
            self._notify_change()

    def poll(self):
        if self.closing:
            return
        try:
            while True:
                status, kind, key, value = self.events.get_nowait()
                if status == 'progress':
                    if not self.stopped.is_set():
                        completed = value.get('completed')
                        total = value.get('total')
                        if isinstance(completed, int) and isinstance(total, int) and total > 0:
                            pct = max(0, min(100, int(round(completed / total * 100))))
                            self.download_bar.setValue(pct)
                            self.download_pct.setText(f"{pct}%")
                    continue
                active = not self._external_locked
                for control in self.controls:
                    control.setEnabled(active)
                self.cancel_btn.hide()
                self.progress_row.hide()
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
                if self.on_model_display_change is not None:
                    self.on_model_display_change()
        except queue.Empty:
            pass


class SetupDialog(QDialog):
    """Standalone modal wrapper around SetupPanel."""

    def __init__(self, parent, config, records_root, runtime, on_apply):
        super().__init__(parent)
        self.setWindowTitle('AI 模型设置')
        self.resize(740, 460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        layout.addWidget(scroll)

        def apply_and_close(cfg, ready_key):
            on_apply(cfg, ready_key)
            self.accept()

        self.panel = SetupPanel(scroll, config, records_root, runtime, apply_and_close)
        scroll.setWidget(self.panel)

    def closeEvent(self, event):
        self.panel.shutdown()
        super().closeEvent(event)
