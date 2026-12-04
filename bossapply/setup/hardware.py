"""Best-effort local measurements. Missing telemetry remains None, never zero."""
import csv
import ctypes
import io
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time


def run_probe(args):
    startupinfo = None
    if sys.platform == 'win32':
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
    result = subprocess.run(args, capture_output=True, text=True, encoding='utf-8', errors='replace',
                            timeout=8, check=True,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                            startupinfo=startupinfo)
    return result.stdout.strip()


def portable_root():
    if not getattr(sys, 'frozen', False):
        return Path(__file__).resolve().parents[2] / 'local-ai'
    directory = Path(sys.executable).resolve().parent
    sibling = directory / 'local-ai'
    # Development builds live in project/dist while the user's existing
    # deployment remains in project/local-ai. Distribution keeps it adjacent.
    project = directory.parent / 'local-ai'
    if not sibling.exists() and directory.name == 'dist' and (project / 'layout.json').is_file():
        return project
    return sibling


def detect_hardware(probe=run_probe):
    report = {'scope': 'desktop_host_only', 'observed_at': time.time(),
              'system': platform.system() or None, 'release': platform.release() or None,
              'system_version': platform.version() or None,
              'architecture': platform.machine() or None, 'cpu': platform.processor() or None,
              'ram_total_bytes': None, 'ram_available_bytes': None, 'gpus': [],
              'gpu_detection': 'unknown', 'inference_backend': 'unknown', 'notes': []}
    try:
        if report['system'] == 'Windows':
            class Memory(ctypes.Structure):
                _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong)] + [
                    (key, ctypes.c_ulonglong) for key in ('total', 'available', 'page_total', 'page_available',
                                                         'virtual_total', 'virtual_available', 'extended')]
            mem = Memory()
            mem.length = ctypes.sizeof(mem)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
                raise OSError('GlobalMemoryStatusEx failed')
            report.update(ram_total_bytes=mem.total, ram_available_bytes=mem.available)
        elif report['system'] == 'Linux':
            lines = Path('/proc/meminfo').read_text().splitlines()
            values = {k: int(v.strip().split()[0]) * 1024 for k, v in (line.split(':', 1) for line in lines)}
            report.update(ram_total_bytes=values.get('MemTotal'), ram_available_bytes=values.get('MemAvailable'))
        elif report['system'] == 'Darwin':
            report['ram_total_bytes'] = int(probe(['sysctl', '-n', 'hw.memsize']))
            report['notes'].append('macOS 可用统一内存未测量，不等同于独立显存')
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError) as exc:
        report['notes'].append('内存检测未知：' + type(exc).__name__)
    try:
        data = probe(['nvidia-smi', '--query-gpu=name,memory.total,memory.free,memory.used,driver_version',
                      '--format=csv,noheader,nounits'])
        for row in csv.reader(io.StringIO(data)):
            if len(row) != 5:
                raise ValueError('unexpected GPU columns')
            def memory(value):
                try:
                    number = float(value)
                    return int(number * 1024**2) if number >= 0 else None
                except (ValueError, OverflowError):
                    return None
            report['gpus'].append({'name': row[0].strip(), 'total_bytes': memory(row[1]),
                                   'free_bytes': memory(row[2]), 'used_bytes': memory(row[3]),
                                   'driver': row[4].strip(), 'source': 'nvidia-smi',
                                   'scope': 'whole_gpu_including_other_processes'})
        if report['gpus']:
            report['gpu_detection'] = 'nvidia_observed'
    except (OSError, ValueError, subprocess.SubprocessError):
        report['notes'].append('NVIDIA 显存遥测未知；不表示没有显卡或显存为零')
    if report['system'] == 'Windows' and not report['gpus']:
        try:
            rows = json.loads(probe(['powershell.exe', '-NoProfile', '-Command',
                                    '[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); '
                                    'Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion | ConvertTo-Json -Compress']))
            for row in (rows if isinstance(rows, list) else [rows]):
                report['gpus'].append({'name': row['Name'], 'driver': row.get('DriverVersion'),
                                       'total_bytes': None, 'free_bytes': None, 'used_bytes': None,
                                       'source': 'Win32_VideoController', 'scope': 'identity_only'})
            report['gpu_detection'] = 'names_only'
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            report['notes'].append('显卡名称检测未知')
    runtime = portable_root() / 'Ollama/v0.40.19/ollama.exe'
    report['ollama_executable'] = str(runtime) if runtime.is_file() else shutil.which('ollama')
    report['notes'].append('驱动或可执行文件存在不代表推理后端已实测；后端以服务驻留数据为准')
    return report
