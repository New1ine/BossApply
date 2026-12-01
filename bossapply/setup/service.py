"""Read-only readiness, explicit model pulls, and phone-free representative trials."""
from dataclasses import asdict
import http.client
import json
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

from .catalog import candidate, estimate_resources
from .config import normalize_setup
from .hardware import detect_hardware, portable_root
from ..analysis import ollama
from ..analysis.contracts import AnalysisError, AnalysisRequest, saved_job
from ..analysis.contracts import ANALYSIS_SCHEMA
from ..analysis.desktop import AnalysisRuntime, StopAwareAnalyzer, check_stop, digest, validate_desktop
from ..analysis.evaluation import model_metadata
from ..analysis.ollama import OllamaAnalyzer, OllamaConfig, ResponseError
from ..analysis.settings import normalize_analysis, resolved_rules
from ..analysis.scoring import evaluate_model_score, score_job
from ..analysis.prompts import load_ai_prompts


def service_scope(base_url, declared='auto'):
    loopback = urlsplit(base_url).hostname in ('localhost', '127.0.0.1', '::1')
    # A tunnel on localhost may still be remote: explicit remote always wins.
    return 'local' if loopback and declared != 'remote' else 'remote'


def model_config(config):
    return OllamaConfig(enabled=True, **{k: v for k, v in normalize_analysis(config['analysis']).items() if k != 'check_limit'})


def available_model_names(config):
    """Read installed names only; no registry downloads or implicit selection."""
    return OllamaAnalyzer(model_config(config)).available_models()


def delete_model(config):
    """Delete the selected model from the target Ollama service and return remaining model names."""
    options = model_config(config)
    if not options.model:
        raise ValueError('请先选择要卸载的模型')
    url = urlsplit(options.base_url)
    klass = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
    connection = klass(url.hostname, url.port, timeout=options.connect_timeout)
    try:
        body = json.dumps({'model': options.model}, ensure_ascii=False).encode('utf-8')
        connection.connect()
        connection.sock.settimeout(options.timeout)
        connection.request('DELETE', url.path.rstrip('/') + '/api/delete', body=body,
                           headers={'Content-Type': 'application/json', 'Connection': 'close'})
        response = connection.getresponse()
        raw = response.read(65536)
        if response.status < 200 or response.status >= 300:
            detail = raw.decode('utf-8', errors='replace').strip()
            raise RuntimeError(f'卸载模型失败（HTTP {response.status}）' + (f'：{detail}' if detail else ''))
    except (socket.timeout, TimeoutError) as exc:
        raise RuntimeError('卸载模型超时，请检查 Ollama 服务状态') from exc
    except OSError as exc:
        raise RuntimeError('无法连接 Ollama 服务，卸载失败') from exc
    finally:
        connection.close()
    return available_model_names(config)


def start_existing_local_service(config):
    """User-triggered launcher for the already-deployed portable runtime only."""
    options = model_config(config)
    url = urlsplit(options.base_url)
    if (service_scope(options.base_url, config.get('setup', {}).get('service_location', 'auto')) != 'local'
            or url.scheme != 'http' or (url.port or 11434) != 11434 or url.path.rstrip('/')):
        raise ValueError('此按钮只启动这台电脑的默认 Ollama；远程或自定义服务请在高级设置中连接')
    script = portable_root() / 'Ollama/Start-Ollama.ps1'
    if sys.platform != 'win32' or not script.is_file():
        raise ValueError('未找到已部署的本机运行时。请先安装 Ollama，或在高级设置中连接已有服务；不会自动下载')
    result = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script)],
                            capture_output=True, text=True, timeout=20,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise ValueError('本机服务未能启动，请检查端口或 local-ai/Ollama/logs；未下载模型')
    for attempt in range(3):
        try:
            return available_model_names(config)
        except AnalysisError:
            if attempt == 2:
                raise
            time.sleep(.2)


def read_residency(analyzer):
    value = analyzer._json_request('GET', '/api/ps', timeout=analyzer.config.check_timeout)
    if not isinstance(value.get('models'), list) or any(not isinstance(row, dict) for row in value['models']):
        raise ResponseError('服务驻留数据无法识别，资源状态未知')
    return value


def threshold_context(config, metadata=None):
    resolved = resolved_rules(config['ai'])
    settings = resolved.to_dict()
    settings.pop('enabled', None)
    settings.pop('auto_apply', None)
    prompts = load_ai_prompts()
    return digest({'model': config['analysis']['model'], 'service': config['analysis']['base_url'],
                   'metadata': metadata, 'rules': settings,
                   'prompt': prompts['jd_score']['system_prompt'],
                   'prompt_version': prompts['jd_score']['version'],
                   'schema': prompts['jd_score']['output_schema'],
                   'parameters': {key: config['analysis'][key] for key in ('num_ctx', 'num_predict', 'think')}})


def inspect_service(config, *, hardware=None, analyzer=None):
    prefs = normalize_setup(config.get('setup', {}))
    options = model_config(config)
    analyzer = analyzer or OllamaAnalyzer(options)
    hardware = detect_hardware() if hardware is None else hardware
    scope = service_scope(options.base_url, prefs['service_location'])
    report = {'client_hardware': hardware, 'service_scope': scope,
              'service_hardware': hardware if scope == 'local' else None,
              'service_hardware_verified': False, 'ready': False, 'compatibility': 'unknown',
              'manual_override': prefs['manual_override'], 'warnings': [], 'metadata': None,
              'threshold_warning': '阈值尚未校准；试跑成功也不代表筛选质量通过'}
    if scope == 'remote':
        report['warnings'].append('远程硬件未知；本机内存、显卡及显存不用于验证远程服务。JD 和岗位规则将发往所填地址。')
    try:
        report['service'] = analyzer.check()
        report['backend'] = {'service': 'Ollama', 'version': report['service']['version'],
                             'resident_runners': [], 'resident_models': None, 'gpu_backend': 'unknown'}
        try:
            residency = read_residency(analyzer)
            report['backend']['resident_models'] = residency.get('models')
            report['backend']['resident_runners'] = sorted({row['runner'] for row in residency.get('models', [])
                                                            if isinstance(row.get('runner'), str)})
        except (AnalysisError, TypeError, KeyError):
            report['warnings'].append('服务驻留与实际推理后端未知；/api/ps 未提供可用数据')
        if report['service']['model_available'] is not True:
            report['status'] = 'model_missing' if options.model else 'model_not_selected'
            return report
        metadata = model_metadata(analyzer)
        report['metadata'] = metadata
        item = candidate(options.model)
        selected, details = metadata['selected'], metadata['details']
        if item and (selected.get('digest', '').removeprefix('sha256:') != item['digest']
                     or details.get('details', {}).get('quantization_level') != item['quantization']):
            report['warnings'].append('当前摘要或量化与候选目录不同，历史证据不适用；请重新验证阈值')
            item = None
        estimate = estimate_resources(item, options.num_ctx, prefs['estimated_concurrency'], details.get('model_info'))
        report['estimate'] = estimate
        report['candidate_evidence'] = item
        caps = details.get('capabilities')
        if isinstance(caps, list) and 'completion' not in caps:
            report.update(status='incompatible', compatibility='incompatible')
            report['warnings'].append('模型明确不支持文本生成；手动覆盖不能补足此能力')
            return report
        info = details.get('model_info', {})
        max_context = info.get(str(info.get('general.architecture')) + '.context_length')
        risk = type(max_context) is int and options.num_ctx > max_context
        if risk:
            report['warnings'].append('配置上下文超过模型声明上限；请降低预算或明确手动试用')
        if scope == 'local':
            total = estimate['total_bytes_range']
            available = hardware.get('ram_available_bytes')
            gpus = hardware.get('gpus', [])
            free_vram = max((g.get('free_bytes') or 0 for g in gpus), default=0)
            if total and available is not None:
                if total[0] > available + free_vram:
                    risk = True
                    report['warnings'].append('估算下界超过当前可用内存与已测显存之和，资源不足风险高')
                else:
                    report['warnings'].append('资源总量未见明显不足，但 CPU/GPU 分配与速度仍需试跑验证')
            else:
                report['warnings'].append('资源估算或可用内存未知，不认定硬件已验证')
        if risk and not prefs['manual_override']:
            report.update(status='needs_override', compatibility='resource_risk')
            return report
        report.update(status='ready', ready=True, compatibility='manual_unverified' if risk else 'service_ready_hardware_unverified')
        context = threshold_context(config, metadata)
        report['trial_context'] = context
        previous = prefs['last_trial_context']
        if previous and previous != context:
            report['threshold_warning'] = '模型摘要、量化、规则或推理参数已变化，请重新验证阈值'
    except (AnalysisError, ValueError, KeyError, TypeError) as exc:
        report.update(status='service_error', error=str(exc))
    return report


def download_preview(config):
    options = model_config(config)
    item = candidate(options.model)
    if item is None:
        raise ValueError('自定义模型下载元数据未知；可使用服务中已有模型，不能在大小与摘要未知时启动下载')
    return {'model': item['name'], 'expected_digest': item['digest'], 'bytes': item['download_bytes'],
            'quantization': item['quantization'], 'reason': item['reason'], 'service': options.base_url,
            'scope': service_scope(options.base_url, config.get('setup', {}).get('service_location', 'auto')),
            'storage': '由目标 Ollama 的 OLLAMA_MODELS 决定；远程文件保存在远程服务端',
            'verification': '服务验证分层 SHA256；客户端再核对最终模型清单摘要与此预览',
            'residuals': '失败/取消可能留下服务端缓存；仅显式重试同一模型，不自动删除共享 blobs 或换模型'}


def download_preview_by_name(config):
    """Build download preview for either a catalog model or an arbitrary Ollama model name."""
    options = model_config(config)
    if not options.model:
        raise ValueError('请先选择或输入模型名称')
    item = candidate(options.model)
    if item is not None:
        return download_preview(config)
    return {
        'model': options.model, 'expected_digest': None, 'bytes': None,
        'quantization': None, 'unverified': True,
        'reason': '用户手动指定的自定义模型（未经验证）',
        'service': options.base_url,
        'scope': service_scope(options.base_url, config.get('setup', {}).get('service_location', 'auto')),
        'storage': '由目标 Ollama 的 OLLAMA_MODELS 决定；远程文件保存在远程服务端',
        'verification': '仅依赖服务端下载完成状态，未核对预设摘要',
        'residuals': '失败/取消可能留下服务端缓存，不自动删除共享 blobs',
    }


class PullCancelled(InterruptedError):
    pass


class ModelPull:
    """One user-requested stream, with socket cancellation and pinned final identity."""
    def __init__(self, config, preview, records, progress=lambda event: None, *, runtime=None, allow_unverified=False):
        expected = download_preview_by_name(config) if allow_unverified else download_preview(config)
        if preview != expected:
            raise ValueError('下载选项已变化，请重新查看版本与大小')
        self.options, self.preview, self.records, self.progress = model_config(config), preview, records, progress
        self.allow_unverified = bool(allow_unverified and preview.get('unverified'))
        self.cancelled = threading.Event()
        self.lock = threading.Lock()
        self.connection = None
        self.transport_socket = None
        self.runtime = runtime or AnalysisRuntime()

    def cancel(self):
        self.cancelled.set()
        with self.lock:
            connection = self.connection
            transport_socket = self.transport_socket or (connection.sock if connection else None)
            if transport_socket:
                try:
                    # HTTPConnection may detach its socket after a response
                    # with Connection: close. Keep the actual read socket.
                    transport_socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                transport_socket.close()
            # The worker owns close(). Clearing HTTPConnection.sock here can
            # make a racing request() silently reconnect after cancellation.

    def run(self, *, user_requested=False):
        if not user_requested:
            raise ValueError('下载只能由用户主动触发')
        try:
            # Windows/transport shutdown may not interrupt an in-flight header
            # read immediately. Reuse the existing cancellable owner wait;
            # the shared runtime prevents starting another network request
            # until the old helper actually exits.
            return self.runtime.call(self._transfer, self.cancelled)
        except InterruptedError as exc:
            self.records.write('download_incomplete', {'cancelled': True, 'error': str(exc),
                               'residuals': self.preview['residuals'], 'server_cancellation_confirmed': False})
            raise PullCancelled('客户端已取消等待；旧网络请求退出前不能重试，服务端缓存可能保留') from exc

    def _transfer(self):
        check_stop(self.cancelled)
        self.records.write('download_requested', self.preview)
        url = urlsplit(self.options.base_url)
        klass = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
        connection = klass(url.hostname, url.port, timeout=self.options.connect_timeout)
        with self.lock:
            self.connection = connection
        started, received, buffer, success, verified = time.monotonic(), 0, bytearray(), False, False
        response = None
        try:
            connection.connect()
            with self.lock:
                self.transport_socket = connection.sock
            check_stop(self.cancelled)
            transport_socket = connection.sock
            transport_socket.settimeout(30)
            connection.request('POST', url.path.rstrip('/') + '/api/pull',
                               body=json.dumps({'model': self.preview['model'], 'stream': True}),
                               headers={'Content-Type': 'application/json', 'Connection': 'close'})
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError(f'下载服务 HTTP {response.status}；未自动重试或换模型')
            while True:
                check_stop(self.cancelled)
                if time.monotonic() - started > 21600:
                    raise RuntimeError('下载超过 6 小时预算，请检查后手动重试')
                chunk = response.read1(65536)
                if not chunk:
                    break
                buffer.extend(chunk)
                received += len(chunk)
                if len(buffer) > 1048576 or received > 32 * 1048576:
                    raise RuntimeError('下载状态流超过限制')
                while b'\n' in buffer:
                    line, _, rest = buffer.partition(b'\n')
                    buffer = bytearray(rest)
                    if not line.strip():
                        continue
                    event = json.loads(line)
                    if not isinstance(event, dict) or 'error' in event:
                        raise RuntimeError('服务报告下载失败：' + str(event))
                    status = event.get('status', '')
                    verified = verified or status == 'verifying sha256 digest'
                    success = success or status == 'success'
                    self.records.write('download_progress', event)
                    check_stop(self.cancelled)
                    self.progress(event)
            if response.length not in (None, 0) or buffer.strip() or not success or (not self.allow_unverified and not verified):
                raise RuntimeError('下载未完整结束或未报告 SHA256 校验；不视为可用')
            check_stop(self.cancelled)
            metadata = model_metadata(StopAwareAnalyzer(self.options, self.cancelled))
            if not self.allow_unverified:
                actual = metadata['selected'].get('digest', '').removeprefix('sha256:')
                if actual != self.preview['expected_digest']:
                    raise RuntimeError('最终模型摘要与下载前展示值不符；保留服务端文件供检查，不自动接受或换模型')
                if metadata['details'].get('details', {}).get('quantization_level') != self.preview['quantization']:
                    raise RuntimeError('服务报告量化与所选版本不符，下载不标记为已验证')
            check_stop(self.cancelled)
            self.records.write('download_verified', {'metadata': metadata, 'elapsed_s': time.monotonic() - started,
                                                     'verification_scope': 'server layer verification plus client manifest comparison'})
            return metadata
        except Exception as exc:
            cancelled = self.cancelled.is_set()
            self.records.write('download_incomplete', {'cancelled': cancelled, 'error': str(exc),
                               'residuals': self.preview['residuals'], 'server_cancellation_confirmed': False})
            if cancelled:
                raise PullCancelled('客户端已取消；服务端可能继续下载，缓存由服务管理，未删除模型文件') from exc
            raise
        finally:
            if response is not None:
                response.close()
            connection.close()
            with self.lock:
                self.connection = None
                self.transport_socket = None


def trial_job(config, job_data, records, stopped, *, runtime=None, hardware_detector=detect_hardware):
    """No phone import or callback. Uses the same direct JD scoring as AI delivery."""
    settings, options = validate_desktop(config)
    runtime = runtime or AnalysisRuntime()
    job = saved_job(job_data)
    if not isinstance(job, dict) or not str(job.get('jd') or '').strip():
        raise ValueError('试跑岗位 JD 不能为空')
    prompts = load_ai_prompts()
    analyzer = StopAwareAnalyzer(options, stopped, prompts=prompts, trace=lambda event: records.write(
        'trial_http', {**event, 'discarded_after_stop': stopped.is_set()}))
    scope = service_scope(options.base_url, config.get('setup', {}).get('service_location', 'auto'))
    samples, sampling_done = [], threading.Event()
    metadata = runtime.call(lambda: model_metadata(analyzer), stopped)
    def sample():
        while not sampling_done.is_set():
            row = {'elapsed_s': time.monotonic() - started}
            if scope == 'local':
                try:
                    row['host'] = hardware_detector()
                except Exception as exc:
                    row.update(host=None, hardware_error=type(exc).__name__)
            else:
                row['host'] = None
            try:
                # /ps is server-reported residency, not a process/GPU peak measurement.
                row['service_residency'] = read_residency(OllamaAnalyzer(options))
            except AnalysisError as exc:
                row.update(service_residency=None, resource_error=str(exc))
            samples.append(row)
            if sampling_done.wait(1):
                break
    started = time.monotonic()
    sampler = threading.Thread(target=sample, daemon=True, name='BossApply-trial-telemetry')
    expectations = settings.expectations
    rules = settings.analysis_rules() if settings.rules else None
    report = {'status': 'failed', 'service_scope': scope, 'metadata': metadata,
              'parameters': asdict(options), 'job': job, 'expectations': expectations,
              'quality_validated': False, 'threshold_validated': False}
    records.write('trial_input', {'request': report, 'prompt_version': prompts['jd_score']['version']})
    sampler.start()
    try:
        score_result = runtime.call(lambda: analyzer.score_jd(expectations, job, rules=rules), stopped)
        after = runtime.call(lambda: model_metadata(analyzer), stopped)
        if metadata != after:
            raise RuntimeError('试跑期间模型标识变化，请重新验证阈值')
        scoring = evaluate_model_score(score_result, settings.scoring.pass_threshold)
        report.update(status='complete', scoring=scoring, analysis=score_result,
                      trial_context=threshold_context(config, metadata))
    except InterruptedError:
        report.update(status='cancelled', error='客户端停止，服务端推理是否停止未知')
        raise
    except (AnalysisError, RuntimeError) as exc:
        report['error'] = str(exc)
    finally:
        report['elapsed_s'] = time.monotonic() - started
        sampling_done.set()
        sampler.join(.1)
        # Copy completed samples only. Late telemetry never becomes a fabricated peak.
        report['resource_samples'] = list(samples)
        report['resource_note'] = '采样可能漏峰值；本机数据含其他程序，/ps 为服务自报；未测到的项目为未知'
        records.write('trial_result', report)
    check_stop(stopped)
    return report
