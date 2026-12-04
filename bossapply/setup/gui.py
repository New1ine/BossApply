"""PySide6 embedded AI model & service section for the Settings drawer.
Workers do I/O; Qt main thread only renders queued results.
"""
from collections import deque
import copy
from pathlib import Path
import queue
import threading
import time
import uuid

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QProgressBar, QSizePolicy, QVBoxLayout, QWidget,
)

from .config import normalize_setup
from .service import (
    ModelPull, PullCancelled, available_model_names, delete_model,
    detect_system_proxy, download_preview_by_name,
    ensure_local_service_proxy_synced, has_local_ollama, inspect_service,
    install_local_ollama_online, install_local_ollama_zip, model_config,
    service_scope, start_existing_local_service,
)
from ..analysis.contracts import AnalysisError
from ..analysis.desktop import digest
from ..analysis.settings import normalize_analysis
from ..app_log import log_error, log_info
from ..diagnostics import Records
from ..theme import (
    HEIGHT_CONTROL, SPACE_1, SPACE_2, SPACE_3, NoWheelComboBox, make_button,
    set_widget_property,
)

# 4 curated tiers shown in fixed order; other installed/custom models appear at the tail.
THINK_TO_LABEL = {False: '关闭（快，推荐）', True: '开启（仅 JD 精筛，慢）'}
LABEL_TO_THINK = {v: k for k, v in THINK_TO_LABEL.items()}
THINK_HINTS = {
    False: '直接输出评分，单条约数秒（列表粗筛始终关闭思考）。',
    True: '仅对 JD 详细打分生效，复杂岗位更细致，但单条耗时显著增加（通常慢 5～10 倍）。',
}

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


def _format_bytes(value: int) -> str:
    if value >= 1024**3:
        return f'{value / 1024**3:.2f} GB'
    if value >= 1024**2:
        return f'{value / 1024**2:.1f} MB'
    if value >= 1024:
        return f'{value / 1024:.0f} KB'
    return f'{value} B'


def _format_speed(bps: float) -> str:
    if bps <= 0:
        return ''
    if bps >= 1024**2:
        return f'{bps / 1024**2:.1f} MB/s'
    if bps >= 1024:
        return f'{bps / 1024:.0f} KB/s'
    return f'{bps:.0f} B/s'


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
    """Flat AI model & Ollama service section embedded inside the Settings drawer."""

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
        self._pending_confirm: tuple[str, dict] | None = None
        self._dl_speed_samples: deque[tuple[float, int]] = deque(maxlen=40)
        self._dl_last_total: int | None = None
        self._dl_proxy_hint: str = ''

        # Preserved config values (no advanced UI fields, still read/written cleanly)
        self._analysis_state = copy.deepcopy(config['analysis'])
        self._setup_state = copy.deepcopy(config['setup'])
        self._service_address = str(self._analysis_state.get('base_url', '')).strip()
        self._model_name = str(self._analysis_state.get('model', '')).strip()

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(SPACE_3)

        # Row 1: Section title + Ollama status dot/text + optional Start local button
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(SPACE_2)
        title = QLabel("AI 模型", self)
        title.setProperty("role", "title")
        top.addWidget(title)
        top.addStretch(1)

        self.service_dot = QLabel("●", self)
        self.service_dot.setProperty("role", "status_dot")
        self.service_dot.setProperty("tone", "neutral")
        top.addWidget(self.service_dot)

        self.service_status_label = QLabel("Ollama 未检测", self)
        self.service_status_label.setProperty("role", "status_text")
        self.service_status_label.setProperty("tone", "neutral")
        top.addWidget(self.service_status_label)

        self.start_local_btn = make_button("启动服务", "secondary", height=HEIGHT_CONTROL, on_click=self.start_local)
        self.start_local_btn.hide()
        top.addWidget(self.start_local_btn)
        self.controls.append(self.start_local_btn)
        root.addLayout(top)

        # Row 2: Model dropdown + status dot/text + Download / Uninstall / Cancel
        model_row = QHBoxLayout()
        model_row.setContentsMargins(0, 0, 0, 0)
        model_row.setSpacing(SPACE_2)

        self.model_menu = NoWheelComboBox(self)
        self.model_menu.setFixedHeight(HEIGHT_CONTROL)
        self.model_menu.setPlaceholderText("请选择模型")
        self.model_menu.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.model_menu.setMinimumContentsLength(10)
        self.model_menu.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.model_menu.currentTextChanged.connect(self._select_model)
        model_row.addWidget(self.model_menu, 1)
        self.controls.append(self.model_menu)

        self.install_dot = QLabel("●", self)
        self.install_dot.setProperty("role", "status_dot")
        self.install_dot.setProperty("tone", "neutral")
        model_row.addWidget(self.install_dot)

        self.install_label = QLabel("待检测", self)
        self.install_label.setProperty("role", "status_text")
        self.install_label.setProperty("tone", "neutral")
        model_row.addWidget(self.install_label)

        self.download_btn = make_button("下载", "primary", height=HEIGHT_CONTROL, on_click=self.download)
        self.download_btn.hide()
        model_row.addWidget(self.download_btn)
        self.controls.append(self.download_btn)

        self.delete_btn = make_button("卸载", "danger_text", height=HEIGHT_CONTROL, on_click=self.uninstall_model)
        self.delete_btn.hide()
        model_row.addWidget(self.delete_btn)
        self.controls.append(self.delete_btn)

        self.cancel_btn = make_button("取消", "ghost", height=HEIGHT_CONTROL, on_click=self.cancel)
        self.cancel_btn.hide()
        model_row.addWidget(self.cancel_btn)
        root.addLayout(model_row)

        # Inline confirmation strip (replaces QMessageBox for download / uninstall)
        self.confirm_box = QFrame(self)
        self.confirm_box.setObjectName("InlineConfirm")
        cb_layout = QVBoxLayout(self.confirm_box)
        cb_layout.setContentsMargins(SPACE_3, SPACE_2, SPACE_3, SPACE_2)
        cb_layout.setSpacing(SPACE_2)
        self.confirm_text = QLabel("", self.confirm_box)
        self.confirm_text.setProperty("role", "muted")
        self.confirm_text.setWordWrap(True)
        cb_layout.addWidget(self.confirm_text)

        cb_actions = QHBoxLayout()
        cb_actions.setContentsMargins(0, 0, 0, 0)
        cb_actions.setSpacing(SPACE_2)
        cb_actions.addStretch(1)
        self.confirm_alt_btn = make_button("导入 ZIP…", "secondary", height=HEIGHT_CONTROL, on_click=self._import_ollama_zip)
        self.confirm_alt_btn.hide()
        cb_actions.addWidget(self.confirm_alt_btn)
        self.confirm_cancel_btn = make_button("取消", "ghost", height=HEIGHT_CONTROL, on_click=self._dismiss_confirm)
        cb_actions.addWidget(self.confirm_cancel_btn)
        self.confirm_ok_btn = make_button("确认", "primary", height=HEIGHT_CONTROL, on_click=self._accept_confirm)
        cb_actions.addWidget(self.confirm_ok_btn)
        cb_layout.addLayout(cb_actions)
        self.confirm_box.hide()
        root.addWidget(self.confirm_box)

        # Download progress row (hidden unless downloading)
        self.progress_row = QWidget(self)
        prog_outer = QVBoxLayout(self.progress_row)
        prog_outer.setContentsMargins(0, 0, 0, 0)
        prog_outer.setSpacing(SPACE_1)
        prog_layout = QHBoxLayout()
        prog_layout.setContentsMargins(0, 0, 0, 0)
        prog_layout.setSpacing(SPACE_2)
        self.download_bar = QProgressBar(self.progress_row)
        self.download_bar.setRange(0, 100)
        self.download_bar.setValue(0)
        self.download_bar.setTextVisible(False)
        prog_layout.addWidget(self.download_bar, 1)
        self.download_pct = QLabel("0%", self.progress_row)
        self.download_pct.setMinimumWidth(84)
        self.download_pct.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.download_pct.setProperty("role", "muted")
        prog_layout.addWidget(self.download_pct)
        prog_outer.addLayout(prog_layout)
        self.download_detail = QLabel("", self.progress_row)
        self.download_detail.setProperty("role", "muted")
        self.download_detail.hide()
        prog_outer.addWidget(self.download_detail)
        self.progress_row.hide()
        root.addWidget(self.progress_row)

        # Inline red error label (hidden unless error)
        self.error_label = QLabel("", self)
        self.error_label.setProperty("role", "error")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        root.addWidget(self.error_label)

        # Collapsible 5-item advanced parameters (collapsed by default)
        self.advanced_open = False
        self.advanced_button = make_button("高级参数 ▸", "ghost", height=HEIGHT_CONTROL, on_click=self.toggle_advanced)
        root.addWidget(self.advanced_button, 0, Qt.AlignLeft)

        self.advanced = QWidget(self)
        adv_layout = QVBoxLayout(self.advanced)
        adv_layout.setContentsMargins(0, 0, 0, 0)
        adv_layout.setSpacing(SPACE_2)

        self.fields: dict[str, QLineEdit] = {}
        for key, label, placeholder in (
            ('base_url', '服务地址', 'http://127.0.0.1:11434'),
            ('model', '模型名', '如 qwen2.5:7b-instruct-q4_K_M'),
        ):
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(SPACE_2)
            lbl = QLabel(label, self.advanced)
            lbl.setFixedWidth(68)
            lbl.setProperty("role", "muted")
            row.addWidget(lbl)
            edit = QLineEdit(str(self._analysis_state.get(key, '')), self.advanced)
            edit.setPlaceholderText(placeholder)
            edit.setFixedHeight(HEIGHT_CONTROL)
            row.addWidget(edit, 1)
            adv_layout.addLayout(row)
            self.fields[key] = edit
            self.controls.append(edit)

        num_row = QHBoxLayout()
        num_row.setContentsMargins(0, 0, 0, 0)
        num_row.setSpacing(SPACE_2)
        for key, label in (('num_ctx', '上下文'), ('timeout', '超时(秒)')):
            lbl = QLabel(label, self.advanced)
            lbl.setFixedWidth(68 if key == 'num_ctx' else 56)
            lbl.setProperty("role", "muted")
            num_row.addWidget(lbl)
            edit = QLineEdit(str(self._analysis_state.get(key, '')), self.advanced)
            edit.setFixedHeight(HEIGHT_CONTROL)
            num_row.addWidget(edit, 1)
            self.fields[key] = edit
            self.controls.append(edit)
        adv_layout.addLayout(num_row)

        think_row = QHBoxLayout()
        think_row.setContentsMargins(0, 0, 0, 0)
        think_row.setSpacing(SPACE_2)
        think_lbl = QLabel("思考模式", self.advanced)
        think_lbl.setFixedWidth(68)
        think_lbl.setProperty("role", "muted")
        think_row.addWidget(think_lbl)
        self.think = NoWheelComboBox(self.advanced)
        self.think.addItems(list(LABEL_TO_THINK))
        self.think.setMinimumWidth(176)
        self.think.setFixedHeight(HEIGHT_CONTROL)
        self.think.setCurrentText(THINK_TO_LABEL.get(self._analysis_state.get('think'), THINK_TO_LABEL[False]))
        think_row.addWidget(self.think)
        think_row.addStretch(1)
        self.controls.append(self.think)
        adv_layout.addLayout(think_row)

        self.think_hint = QLabel(self.advanced)
        self.think_hint.setProperty("role", "muted")
        self.think_hint.setWordWrap(True)
        self._update_think_hint()
        adv_layout.addWidget(self.think_hint)

        self.advanced.hide()
        root.addWidget(self.advanced)

        self.fields['base_url'].textChanged.connect(self._on_base_url_edit)
        self.fields['model'].textChanged.connect(self._on_model_edit)
        self.fields['num_ctx'].textChanged.connect(self._on_param_edit)
        self.fields['timeout'].textChanged.connect(self._on_param_edit)
        self.think.currentTextChanged.connect(self._on_param_edit)

        self._auto_inspect_timer = QTimer(self)
        self._auto_inspect_timer.setSingleShot(True)
        self._auto_inspect_timer.timeout.connect(self._run_auto_inspect)

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self.poll)
        self._poll_timer.start(80)

        self.render_models()
        self._update_install_indicator()

    def model_text(self) -> str:
        return self._model_name

    def toggle_advanced(self):
        self.advanced_open = not self.advanced_open
        self.advanced.setVisible(self.advanced_open)
        self.advanced_button.setText("高级参数 ▾" if self.advanced_open else "高级参数 ▸")

    def _on_base_url_edit(self, text: str):
        if self._suspend_signals:
            return
        self.set_base_url(text)

    def _on_model_edit(self, text: str):
        if self._suspend_signals:
            return
        self.choose(text)

    def _update_think_hint(self):
        think_val = LABEL_TO_THINK.get(self.think.currentText(), False)
        self.think_hint.setText(THINK_HINTS.get(think_val, THINK_HINTS[False]))

    def _on_param_edit(self, *_):
        if self._suspend_signals:
            return
        self._analysis_state['num_ctx'] = self.fields['num_ctx'].text().strip()
        self._analysis_state['timeout'] = self.fields['timeout'].text().strip()
        self._analysis_state['think'] = LABEL_TO_THINK.get(self.think.currentText(), False)
        self._update_think_hint()
        self._notify_change()
        self._schedule_auto_inspect()

    def set_base_url(self, url: str):
        address = str(url or '').strip()
        if address == self._service_address:
            return
        self._service_address = address
        self._analysis_state['base_url'] = address
        if self.fields['base_url'].text().strip() != address:
            self._suspend_signals = True
            try:
                self.fields['base_url'].setText(address)
            finally:
                self._suspend_signals = False
        self.installed_models = None
        self.service_connected = None
        self.report = self.report_key = self.trial_context = None
        self._apply_when_ready = False
        self._dismiss_confirm()
        self.render_models()
        self._update_service_indicator()
        self._update_install_indicator()
        if self.on_model_display_change is not None:
            self.on_model_display_change()
        self._notify_change()
        self._schedule_auto_inspect()

    def _notify_change(self, *_):
        if not self._suspend_signals and self.on_change is not None:
            self.on_change()

    def _schedule_auto_inspect(self):
        if self.closing or self._suspend_signals:
            return
        self._auto_inspect_timer.start(800)

    def _run_auto_inspect(self):
        if self.closing or self._external_locked or (self.worker and self.worker.is_alive()):
            return
        if self.service_connected is not None:
            self.inspect(apply=True, silent=True)

    def sync_config(self, config):
        self.config = copy.deepcopy(config)

    def export_settings(self, cfg):
        cfg['analysis'].update(copy.deepcopy(self._analysis_state))
        cfg['analysis']['model'] = self._model_name
        cfg['analysis']['base_url'] = self._service_address
        cfg['analysis']['num_ctx'] = self.fields['num_ctx'].text().strip()
        cfg['analysis']['timeout'] = self.fields['timeout'].text().strip()
        cfg['analysis']['think'] = LABEL_TO_THINK.get(self.think.currentText(), False)
        cfg['setup'].update(copy.deepcopy(self._setup_state))

    def load_settings(self, cfg):
        self._suspend_signals = True
        try:
            self.config = copy.deepcopy(cfg)
            self._analysis_state = copy.deepcopy(cfg['analysis'])
            self._setup_state = copy.deepcopy(cfg['setup'])
            self._service_address = str(cfg['analysis']['base_url']).strip()
            self._model_name = str(cfg['analysis']['model']).strip()
            for key in ('base_url', 'model', 'num_ctx', 'timeout'):
                self.fields[key].setText(str(cfg['analysis'][key]))
            self.think.setCurrentText(THINK_TO_LABEL.get(cfg['analysis']['think'], THINK_TO_LABEL[False]))
            self._update_think_hint()
        finally:
            self._suspend_signals = False
        self._dismiss_confirm()
        self.render_models()
        self._update_install_indicator()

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

    def _is_local_service(self) -> bool:
        try:
            return service_scope(
                self._service_address,
                self._setup_state.get('service_location', 'auto'),
            ) == 'local'
        except ValueError:
            return False

    def _update_service_indicator(self):
        if self.service_connected is True:
            set_widget_property(self.service_dot, "tone", "success")
            self.service_status_label.setText("Ollama 已连接")
            set_widget_property(self.service_status_label, "tone", "success")
            self.start_local_btn.hide()
        elif self.service_connected is False:
            set_widget_property(self.service_dot, "tone", "danger")
            self.service_status_label.setText("Ollama 未连接")
            set_widget_property(self.service_status_label, "tone", "danger")
            local = self._is_local_service()
            if local:
                self.start_local_btn.setText("启动服务" if has_local_ollama() else "安装 Ollama")
                set_widget_property(self.start_local_btn, "variant", "primary")
            self.start_local_btn.setVisible(local)
        else:
            set_widget_property(self.service_dot, "tone", "neutral")
            self.service_status_label.setText("Ollama 未检测")
            set_widget_property(self.service_status_label, "tone", "neutral")
            self.start_local_btn.hide()
        if self.on_service_status is not None:
            self.on_service_status(self.service_connected, self.installed_models)

    def _update_install_indicator(self):
        selected = self.model_text()
        busy = bool(self.worker and self.worker.is_alive())
        if self.service_connected is False:
            set_widget_property(self.install_dot, "tone", "neutral")
            if self._is_local_service() and not has_local_ollama():
                self.install_label.setText("需先安装 Ollama")
            else:
                self.install_label.setText("需先启动服务")
            set_widget_property(self.install_label, "tone", "neutral")
            self.download_btn.hide()
            self.delete_btn.hide()
            return
        if not selected:
            set_widget_property(self.install_dot, "tone", "neutral")
            self.install_label.setText("未选择")
            set_widget_property(self.install_label, "tone", "neutral")
            self.download_btn.hide()
            self.delete_btn.hide()
            return
        if self.installed_models is None:
            set_widget_property(self.install_dot, "tone", "neutral")
            self.install_label.setText("待检测")
            set_widget_property(self.install_label, "tone", "neutral")
            self.delete_btn.hide()
            self.download_btn.setVisible(not busy)
            return
        installed = selected in self.installed_models or any(
            m == selected or m == f"{selected}:latest" for m in self.installed_models
        )
        if installed:
            set_widget_property(self.install_dot, "tone", "success")
            self.install_label.setText("已安装")
            set_widget_property(self.install_label, "tone", "success")
            self.download_btn.hide()
            self.delete_btn.setVisible(not busy)
        else:
            set_widget_property(self.install_dot, "tone", "neutral")
            self.install_label.setText("未安装")
            set_widget_property(self.install_label, "tone", "neutral")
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
                self.model_menu.setCurrentIndex(-1)
        finally:
            self.model_menu.blockSignals(False)

    def _select_model(self, label):
        name = self.option_names.get(label)
        if name:
            self._user_picked_model = True
            self.choose(name)

    def choose(self, name):
        clean = str(name or '').strip()
        if self.fields['model'].text().strip() != clean:
            self._suspend_signals = True
            try:
                self.fields['model'].setText(clean)
            finally:
                self._suspend_signals = False
        if clean != self._model_name:
            self._model_name = clean
            self._analysis_state['model'] = clean
            self.report = self.report_key = self.trial_context = None
            self._apply_when_ready = False
            self._dismiss_confirm()
            self._clear_error()
            if self.on_model_display_change is not None:
                self.on_model_display_change()
            self._notify_change()
            self._schedule_auto_inspect()
        self.render_models()
        self._update_install_indicator()

    def set_controls_enabled(self, enabled: bool):
        self._external_locked = not enabled
        active = enabled and not (self.worker and self.worker.is_alive())
        for control in self.controls:
            control.setEnabled(active)
        if not active:
            self._dismiss_confirm()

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

    def startup_auto_connect(self):
        """Silently probe Ollama on app startup; if local Ollama is installed but stopped, try starting it once."""
        if self._external_locked or (self.worker and self.worker.is_alive()):
            return
        if self.service_connected is True:
            return
        try:
            cfg = self.current()
        except ValueError:
            return
        is_local = self._is_local_service()
        self._apply_when_ready = True

        def task(_records):
            report = inspect_service(cfg)
            svc = report.get('service') or {}
            if not svc.get('connected') and is_local and has_local_ollama():
                try:
                    start_existing_local_service(cfg, stopped=self.stopped)
                    report = inspect_service(cfg)
                except (ValueError, AnalysisError, OSError, RuntimeError):
                    pass
            return report

        self.launch('startup_inspect', task, cfg, silent=True)

    def refresh_models(self):
        try:
            cfg = self.current()
            self.launch('models', lambda records: available_model_names(cfg), cfg)
        except ValueError as exc:
            self.show(str(exc), is_error=True)

    def start_local(self):
        try:
            cfg = self.current()
        except ValueError as exc:
            self.show(str(exc), is_error=True)
            return
        if has_local_ollama():
            self.launch('start', lambda records: start_existing_local_service(cfg, stopped=self.stopped), cfg)
            return
        text = "未检测到本机 Ollama。可自动下载便携版（有代理走官方源，无代理走国内镜像），或导入本地 ollama-windows-amd64.zip。"
        self._show_confirm('install_ollama', {'cfg': cfg}, text, '在线安装', 'primary', show_alt=True)

    def _import_ollama_zip(self):
        pending = self._pending_confirm
        if pending is None or pending[0] != 'install_ollama':
            return
        cfg = pending[1]['cfg']
        selected, _ = QFileDialog.getOpenFileName(
            self, "选择 Ollama Windows 便携包", "", "ZIP 压缩包 (*.zip);;所有文件 (*)",
        )
        if not selected:
            return
        self._dismiss_confirm()
        events = self.events
        self.launch(
            'install_ollama',
            lambda records: install_local_ollama_zip(
                cfg, selected,
                progress_cb=lambda ev: events.put(('progress', '', '', ev)),
                stopped=self.stopped,
            ),
            cfg,
        )

    def launch(self, kind, function, cfg, *, silent=False):
        if self.worker and self.worker.is_alive():
            return
        if self.runtime.pending is not None and self.runtime.pending.is_alive():
            if not silent:
                self.show('上次请求尚未退出，请稍后再试', is_error=True)
            return
        self._dismiss_confirm()
        self.stopped = threading.Event()
        if kind not in ('inspect', 'startup_inspect'):
            self._apply_when_ready = False
        self.report = None
        self.report_key = None
        for control in self.controls:
            control.setEnabled(False)
        if kind in ('download', 'install_ollama'):
            self._dl_speed_samples.clear()
            self._dl_last_total = None
            self._dl_proxy_hint = '代理' if detect_system_proxy() else '直连'
            self.download_detail.setText('')
            self.download_detail.hide()
            self.download_btn.hide()
            self.delete_btn.hide()
            self.cancel_btn.show()
            if kind == 'install_ollama':
                self.download_bar.setRange(0, 0)
                self.download_pct.setText('连接中…')
            else:
                self.download_bar.setRange(0, 100)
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

    def _show_confirm(self, action: str, payload: dict, text: str, ok_label: str, ok_variant: str, *, show_alt: bool = False):
        self._pending_confirm = (action, payload)
        self.confirm_text.setText(text)
        self.confirm_ok_btn.setText(ok_label)
        set_widget_property(self.confirm_ok_btn, "variant", ok_variant)
        self.confirm_alt_btn.setVisible(show_alt)
        self.confirm_box.show()

    def _dismiss_confirm(self):
        self._pending_confirm = None
        self.confirm_alt_btn.hide()
        self.confirm_box.hide()

    def _accept_confirm(self):
        pending = self._pending_confirm
        self._dismiss_confirm()
        if pending is None:
            return
        action, payload = pending
        if action == 'download':
            self._start_download(payload['cfg'], payload['preview'])
        elif action == 'delete':
            cfg = payload['cfg']
            self.launch('delete', lambda records: delete_model(cfg), cfg)
        elif action == 'install_ollama':
            cfg = payload['cfg']
            events = self.events
            self.launch(
                'install_ollama',
                lambda records: install_local_ollama_online(
                    cfg,
                    progress_cb=lambda ev: events.put(('progress', '', '', ev)),
                    stopped=self.stopped,
                ),
                cfg,
            )

    def download(self):
        try:
            cfg = self.current()
            preview = download_preview_by_name(cfg)
        except ValueError as exc:
            self.show(str(exc), is_error=True)
            return
        size_line = size(preview['bytes']) if preview.get('bytes') else '未知（自定义模型，未经验证）'
        text = f"下载模型 {preview['model']}（{size_line}）到 {preview['service']}？"
        self._show_confirm('download', {'cfg': cfg, 'preview': preview}, text, '确认下载', 'primary')

    def _start_download(self, cfg, preview):
        def download_task(records):
            events = self.events
            try:
                if ensure_local_service_proxy_synced(cfg, stopped=self.stopped):
                    events.put(('progress', '', '', {'stage': 'proxy_sync'}))
            except (OSError, ValueError, AnalysisError):
                pass
            if self.stopped.is_set():
                raise PullCancelled('已取消下载')
            self.pull = ModelPull(
                cfg, preview, records, lambda event: events.put(('progress', '', '', event)),
                runtime=self.runtime, allow_unverified=bool(preview.get('unverified')),
                use_mirror=True,
            )
            if self.stopped.is_set():
                self.pull.cancel()
            self.pull.run(user_requested=True)
            if self.stopped.is_set():
                raise PullCancelled('已取消下载')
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
        text = f"确定从 Ollama 卸载 {model}？卸载后如需使用需重新下载。"
        self._show_confirm('delete', {'cfg': cfg}, text, '确认卸载', 'danger_text')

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
        self._dismiss_confirm()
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
        if self._user_picked_model:
            return
        current = self.model_text()
        target = None
        if installed:
            if not current or current not in installed:
                target = installed[0]
        elif not current:
            # Fresh Ollama with no models yet: preselect the recommended curated tier so Download is immediately ready.
            target = 'qwen2.5:7b-instruct-q4_K_M'
        if target:
            self._suspend_signals = True
            try:
                self._model_name = target
                self._analysis_state['model'] = target
                self.fields['model'].setText(target)
            finally:
                self._suspend_signals = False
            self.render_models()
            if self.on_model_display_change is not None:
                self.on_model_display_change()
            self._notify_change()

    def _update_download_speed(self, completed: int, total: int) -> float:
        now = time.monotonic()
        if self._dl_last_total != total or (self._dl_speed_samples and completed < self._dl_speed_samples[-1][1]):
            self._dl_speed_samples.clear()
            self._dl_last_total = total
        self._dl_speed_samples.append((now, completed))
        while len(self._dl_speed_samples) > 2 and now - self._dl_speed_samples[0][0] > 3.0:
            self._dl_speed_samples.popleft()
        if len(self._dl_speed_samples) < 2:
            return 0.0
        dt = self._dl_speed_samples[-1][0] - self._dl_speed_samples[0][0]
        db = self._dl_speed_samples[-1][1] - self._dl_speed_samples[0][1]
        return (db / dt) if dt > 0.05 and db > 0 else 0.0

    def _set_download_detail(self, text: str):
        if text:
            self.download_detail.setText(text)
            self.download_detail.show()
        else:
            self.download_detail.setText('')
            self.download_detail.hide()

    def poll(self):
        if self.closing:
            return
        try:
            while True:
                status, kind, key, value = self.events.get_nowait()
                if status == 'progress':
                    if not self.stopped.is_set():
                        stage = value.get('stage')
                        completed = value.get('completed')
                        total = value.get('total')
                        if stage == 'starting':
                            self.download_bar.setRange(0, 0)
                            self.download_pct.setText("启动中…")
                            self._set_download_detail('')
                        elif stage == 'proxy_sync':
                            self.download_bar.setRange(0, 0)
                            self.download_pct.setText("同步代理…")
                            self._set_download_detail('已按当前系统代理重启本地 Ollama')
                        elif stage == 'extract':
                            self.download_bar.setRange(0, 100)
                            pct = max(0, min(100, int(round(completed / total * 100)))) if isinstance(completed, int) and isinstance(total, int) and total > 0 else 0
                            self.download_bar.setValue(pct)
                            self.download_pct.setText(f"解压中 {pct}%")
                            self._set_download_detail('')
                        elif stage == 'verify':
                            self.download_bar.setRange(0, 100)
                            pct = max(0, min(100, int(round(completed / total * 100)))) if isinstance(completed, int) and isinstance(total, int) and total > 0 else 0
                            self.download_bar.setValue(pct)
                            self.download_pct.setText(f"校验中 {pct}%")
                            self._set_download_detail('SHA256 完整性校验')
                        elif stage == 'import':
                            if isinstance(completed, int) and isinstance(total, int) and total > 0:
                                self.download_bar.setRange(0, 100)
                                pct = max(0, min(100, int(round(completed / total * 100))))
                                self.download_bar.setValue(pct)
                                self.download_pct.setText(f"导入中 {pct}%")
                                self._set_download_detail('正在注册到本机 Ollama')
                            else:
                                self.download_bar.setRange(0, 0)
                                self.download_pct.setText("导入中…")
                                self._set_download_detail('正在注册到本机 Ollama')
                        elif stage == 'download':
                            source = value.get('source') or ''
                            proxy_tag = '代理' if value.get('proxy') else '直连'
                            src_desc = f'{source}（{proxy_tag}）' if source else proxy_tag
                            if isinstance(completed, int) and isinstance(total, int) and total > 0:
                                self.download_bar.setRange(0, 100)
                                pct = max(0, min(100, int(round(completed / total * 100))))
                                self.download_bar.setValue(pct)
                                self.download_pct.setText(f"下载中 {pct}%")
                                speed = _format_speed(self._update_download_speed(completed, total))
                                parts = [p for p in (speed, f'{_format_bytes(completed)} / {_format_bytes(total)}', src_desc) if p]
                                self._set_download_detail(' · '.join(parts))
                            else:
                                self.download_bar.setRange(0, 0)
                                self.download_pct.setText("连接中…")
                                self._set_download_detail(f'正在连接 {src_desc}…' if source else '')
                        elif isinstance(completed, int) and isinstance(total, int) and total > 0:
                            self.download_bar.setRange(0, 100)
                            pct = max(0, min(100, int(round(completed / total * 100))))
                            self.download_bar.setValue(pct)
                            self.download_pct.setText(f"{pct}%")
                            speed = _format_speed(self._update_download_speed(completed, total))
                            parts = [p for p in (speed, f'{_format_bytes(completed)} / {_format_bytes(total)}', self._dl_proxy_hint) if p]
                            self._set_download_detail(' · '.join(parts))
                    continue
                active = not self._external_locked
                for control in self.controls:
                    control.setEnabled(active)
                self.cancel_btn.hide()
                self.download_bar.setRange(0, 100)
                self._set_download_detail('')
                self.progress_row.hide()
                self.pull = None
                try:
                    current_key = readiness_key(self.current())
                except ValueError:
                    current_key = None
                if self.stopped.is_set():
                    self._update_install_indicator()
                    self.show('操作已取消')
                elif key != current_key:
                    self._update_install_indicator()
                    self.show('设置已变化，旧结果已丢弃')
                elif status == 'error':
                    if kind in ('models', 'start', 'install_ollama'):
                        self.service_connected = False
                        self._update_service_indicator()
                    self._update_install_indicator()
                    self.show(value, is_error=True)
                elif kind == 'delete':
                    self.installed_models = value
                    self.service_connected = True
                    self.report = self.report_key = self.trial_context = None
                    self.render_models()
                    self._update_service_indicator()
                    self._update_install_indicator()
                    self.show('模型已卸载')
                elif kind in ('models', 'start', 'install_ollama'):
                    self.installed_models = value
                    self.service_connected = True
                    self._auto_mount_installed_model(value)
                    self.render_models()
                    self._update_service_indicator()
                    self._update_install_indicator()
                    self.show('Ollama 已安装并启动' if kind == 'install_ollama' else '已连接 Ollama 服务')
                else:
                    self.report, self.report_key = value, key
                    svc = value.get('service') or {}
                    self.service_connected = bool(svc.get('connected'))
                    names = svc.get('available_models')
                    if isinstance(names, list) and all(isinstance(name, str) and name.strip() for name in names):
                        self.installed_models = list(dict.fromkeys(names))
                        if kind in ('inspect', 'startup_inspect'):
                            self._auto_mount_installed_model(self.installed_models)
                        self.render_models()
                    self._update_service_indicator()
                    self._update_install_indicator()
                    if value.get('status') == 'service_error':
                        if kind != 'startup_inspect':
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
