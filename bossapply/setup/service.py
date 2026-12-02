"""Read-only readiness, explicit model pulls, and phone-free representative trials."""
from dataclasses import asdict
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import zipfile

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


OLLAMA_GITHUB_URL = 'https://github.com/ollama/ollama/releases/latest/download/ollama-windows-amd64.zip'
OLLAMA_MIRROR_URLS = (
    'https://gh-proxy.com/' + OLLAMA_GITHUB_URL,
    'https://ghfast.top/' + OLLAMA_GITHUB_URL,
)


def _portable_ollama_exe() -> Path | None:
    root = portable_root()
    layout_path = root / 'layout.json'
    if layout_path.is_file():
        try:
            data = json.loads(layout_path.read_text(encoding='utf-8-sig'))
            rel = data.get('runtime')
            if isinstance(rel, str) and rel.strip():
                candidate_exe = (root / rel).resolve()
                if candidate_exe.is_file():
                    return candidate_exe
        except (OSError, ValueError):
            pass
    ollama_dir = root / 'Ollama'
    if ollama_dir.is_dir():
        for exe in ollama_dir.rglob('ollama.exe'):
            if exe.is_file():
                return exe
    return None


def _system_ollama_exe() -> Path | None:
    found = shutil.which('ollama')
    if found:
        return Path(found).resolve()
    if sys.platform == 'win32':
        local_app = os.environ.get('LOCALAPPDATA')
        if local_app:
            candidate_exe = Path(local_app) / 'Programs' / 'Ollama' / 'ollama.exe'
            if candidate_exe.is_file():
                return candidate_exe
    return None


def has_local_ollama() -> bool:
    return _portable_ollama_exe() is not None or _system_ollama_exe() is not None


def _has_system_proxy() -> bool:
    proxies = urllib.request.getproxies()
    return bool(proxies.get('https') or proxies.get('http') or proxies.get('all'))


def ollama_download_urls() -> list[str]:
    if _has_system_proxy():
        return [OLLAMA_GITHUB_URL, *OLLAMA_MIRROR_URLS]
    return [*OLLAMA_MIRROR_URLS, OLLAMA_GITHUB_URL]


def _extract_ollama_zip(zip_path: Path, *, progress_cb=None, stopped=None) -> Path:
    zip_file = Path(zip_path)
    if not zip_file.is_file():
        raise ValueError(f'找不到安装包：{zip_file}')
    root = portable_root()
    ollama_dir = root / 'Ollama'
    models_dir = root / 'OllamaModels'
    target_dir = ollama_dir / 'runtime'
    staging_dir = ollama_dir / 'runtime.staging'
    ollama_dir.mkdir(parents=True, exist_ok=True)
    models_dir.mkdir(parents=True, exist_ok=True)
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)

    try:
        with zipfile.ZipFile(zip_file, 'r') as zf:
            members = zf.infolist()
            exe_rel = None
            for info in members:
                name = info.filename.replace('\\', '/')
                if name.startswith('/') or '..' in Path(name).parts:
                    raise ValueError('安装包包含非法路径，已拒绝解压')
                if name.lower().endswith('/ollama.exe') or name.lower() == 'ollama.exe':
                    exe_rel = name
            if not exe_rel:
                raise ValueError('所选 ZIP 中未找到 ollama.exe，请确认是官方 Windows 便携包')
            total_bytes = sum(max(0, info.file_size) for info in members) or len(members) or 1
            done_bytes = 0
            if progress_cb is not None:
                progress_cb({'completed': 0, 'total': total_bytes, 'stage': 'extract'})
            for info in members:
                if stopped is not None and stopped.is_set():
                    raise RuntimeError('已取消安装')
                zf.extract(info, staging_dir)
                done_bytes += max(0, info.file_size) if total_bytes > len(members) else 1
                if progress_cb is not None:
                    progress_cb({'completed': done_bytes, 'total': total_bytes, 'stage': 'extract'})
    except zipfile.BadZipFile as exc:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise ValueError('所选文件不是有效的 ZIP 压缩包') from exc
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    if target_dir.exists():
        shutil.rmtree(target_dir, ignore_errors=True)
    staging_dir.rename(target_dir)
    installed_exe = (target_dir / exe_rel).resolve()
    rel_runtime = installed_exe.relative_to(root.resolve()).as_posix()
    layout = {'runtime': rel_runtime, 'models': 'OllamaModels', 'host': '127.0.0.1:11434'}
    (root / 'layout.json').write_text(json.dumps(layout, ensure_ascii=False, indent=2), encoding='utf-8')
    return installed_exe


def _close_http_response(resp):
    if resp is None:
        return
    sock = None
    fp = getattr(resp, 'fp', None)
    if fp is not None:
        raw = getattr(fp, 'raw', fp)
        sock = getattr(raw, '_sock', None) or getattr(fp, '_sock', None)
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass
    try:
        resp.close()
    except OSError:
        pass


def install_local_ollama_zip(config, zip_path, *, progress_cb=None, stopped=None):
    """Extract a user-supplied ollama-windows-amd64.zip into local-ai/Ollama and start it."""
    _extract_ollama_zip(Path(zip_path), progress_cb=progress_cb, stopped=stopped)
    if stopped is not None and stopped.is_set():
        raise RuntimeError('已取消安装')
    if progress_cb is not None:
        progress_cb({'stage': 'starting'})
    return start_existing_local_service(config, stopped=stopped)


def install_local_ollama_online(config, *, progress_cb=None, stopped=None):
    """Download ollama-windows-amd64.zip (proxy->official, no-proxy->mirror), extract, and start."""
    root = portable_root()
    ollama_dir = root / 'Ollama'
    ollama_dir.mkdir(parents=True, exist_ok=True)
    part_path = ollama_dir / 'ollama-windows-amd64.zip.part'
    zip_path = ollama_dir / 'ollama-windows-amd64.zip'

    if progress_cb is not None:
        progress_cb({'completed': 0, 'total': 0, 'stage': 'download'})

    urls = ollama_download_urls()
    resp_lock = threading.Lock()
    active_resp = [None]

    def _download_all():
        last_error = None
        downloaded_ok = False
        for url in urls:
            if stopped is not None and stopped.is_set():
                raise RuntimeError('已取消下载')
            if part_path.exists():
                part_path.unlink(missing_ok=True)
            try:
                req = urllib.request.Request(url, headers={'User-Agent': 'BossApply/1.0'})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    with resp_lock:
                        active_resp[0] = resp
                    try:
                        total_hdr = resp.headers.get('Content-Length')
                        total = int(total_hdr) if total_hdr and total_hdr.isdigit() else 0
                        completed = 0
                        with open(part_path, 'wb') as out:
                            while True:
                                if stopped is not None and stopped.is_set():
                                    raise RuntimeError('已取消下载')
                                chunk = resp.read(262144)
                                if not chunk:
                                    break
                                out.write(chunk)
                                completed += len(chunk)
                                if progress_cb is not None and total > 0:
                                    progress_cb({'completed': completed, 'total': total, 'stage': 'download'})
                    finally:
                        with resp_lock:
                            if active_resp[0] is resp:
                                active_resp[0] = None
                if part_path.stat().st_size < 1_000_000:
                    raise RuntimeError('下载文件不完整，尝试下一个镜像源')
                if zip_path.exists():
                    zip_path.unlink(missing_ok=True)
                part_path.rename(zip_path)
                downloaded_ok = True
                break
            except (urllib.error.URLError, OSError, RuntimeError) as exc:
                part_path.unlink(missing_ok=True)
                if stopped is not None and stopped.is_set():
                    raise RuntimeError('已取消下载') from exc
                last_error = exc
        if not downloaded_ok:
            raise RuntimeError(f'下载 Ollama 失败，可手动下载后使用「导入 ZIP…」：{last_error}')

    if stopped is None:
        _download_all()
    else:
        outcome = {}
        done = threading.Event()

        def _worker():
            try:
                _download_all()
            except BaseException as exc:
                outcome['error'] = exc
            finally:
                done.set()

        thread = threading.Thread(target=_worker, daemon=True, name='BossApply-ollama-download')
        thread.start()
        while not done.wait(0.05):
            if stopped.is_set():
                with resp_lock:
                    resp = active_resp[0]
                _close_http_response(resp)
                raise RuntimeError('已取消下载')
        if stopped.is_set():
            raise RuntimeError('已取消下载')
        if 'error' in outcome:
            raise outcome['error']

    try:
        _extract_ollama_zip(zip_path, progress_cb=progress_cb, stopped=stopped)
    finally:
        zip_path.unlink(missing_ok=True)
    if stopped is not None and stopped.is_set():
        raise RuntimeError('已取消安装')
    if progress_cb is not None:
        progress_cb({'stage': 'starting'})
    return start_existing_local_service(config, stopped=stopped)


def start_existing_local_service(config, *, stopped=None):
    """User-triggered launcher for portable or system-installed local Ollama."""
    if stopped is not None and stopped.is_set():
        raise RuntimeError('已取消操作')
    options = model_config(config)
    url = urlsplit(options.base_url)
    if (service_scope(options.base_url, config.get('setup', {}).get('service_location', 'auto')) != 'local'
            or url.scheme != 'http' or (url.port or 11434) != 11434 or url.path.rstrip('/')):
        raise ValueError('此按钮只启动这台电脑的默认 Ollama；远程或自定义服务请在高级参数中连接')

    portable_exe = _portable_ollama_exe()
    script = portable_root() / 'Ollama/Start-Ollama.ps1'
    if sys.platform == 'win32' and script.is_file() and (portable_exe is not None or _system_ollama_exe() is None):
        result = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script)],
                                capture_output=True, text=True, timeout=20,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if result.returncode:
            raise ValueError('本机服务未能启动，请检查端口或 local-ai/Ollama/logs；未下载模型')
    else:
        exe = portable_exe or _system_ollama_exe()
        if exe is None:
            raise ValueError('未找到本机 Ollama，请点击「安装 Ollama」在线安装或导入 ZIP')
        env = os.environ.copy()
        env['OLLAMA_HOST'] = '127.0.0.1:11434'
        if portable_exe is not None:
            models_dir = portable_root() / 'OllamaModels'
            models_dir.mkdir(parents=True, exist_ok=True)
            env['OLLAMA_MODELS'] = str(models_dir)
        subprocess.Popen(
            [str(exe), 'serve'],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )

    for attempt in range(15):
        if stopped is not None and stopped.is_set():
            raise RuntimeError('已取消操作')
        try:
            return available_model_names(config)
        except AnalysisError:
            if attempt == 14:
                raise
            if stopped is not None:
                if stopped.wait(.3):
                    raise RuntimeError('已取消操作')
            else:
                time.sleep(.3)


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
