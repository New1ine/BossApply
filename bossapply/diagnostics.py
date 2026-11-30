"""Append-only private run diagnostics, independent of model dependencies."""
import json
from pathlib import Path
import threading
import time


class Records:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()

    def write(self, kind, value):
        with self.lock:
            at = time.time()
            with (self.directory / 'analysis.jsonl').open('a', encoding='utf-8') as file:
                file.write(json.dumps({'at': at, 'kind': kind, 'value': value},
                                      ensure_ascii=False, allow_nan=False) + '\n')
            from .analysis_log import readable_event
            readable = readable_event(kind, value)
            if readable:
                with (self.directory / 'analysis.txt').open('a', encoding='utf-8') as file:
                    file.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(at))} [{kind}] ---\n{readable}\n")
