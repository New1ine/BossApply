"""Externalized AI prompt and output schema configuration loader."""
import copy
import json
import os
from pathlib import Path
import sys

from .. import PROJECT_ROOT


_BUILTIN_FILENAME = 'ai_prompts.json'


def _builtin_prompts_path():
    if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
        bundled = Path(sys._MEIPASS) / 'bossapply' / 'analysis' / _BUILTIN_FILENAME
        if bundled.is_file():
            return bundled
    return Path(__file__).resolve().parent / _BUILTIN_FILENAME


def user_prompts_path():
    base = (
        Path(os.environ.get('APPDATA') or Path.home()) / 'BossApply'
        if getattr(sys, 'frozen', False)
        else PROJECT_ROOT
    )
    return base / _BUILTIN_FILENAME


def _validate_section(data, name):
    section = data.get(name)
    if not isinstance(section, dict):
        raise ValueError(f'AI 提示词配置缺少 {name} 段')
    version = section.get('version')
    prompt = section.get('system_prompt')
    schema = section.get('output_schema')
    if not isinstance(version, str) or not version.strip():
        raise ValueError(f'AI 提示词配置 {name}.version 必须为非空文本')
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError(f'AI 提示词配置 {name}.system_prompt 必须为非空文本')
    if not isinstance(schema, dict) or schema.get('type') != 'object':
        raise ValueError(f'AI 提示词配置 {name}.output_schema 必须为对象 Schema')
    temperature = section.get('temperature', 0)
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not 0 <= temperature <= 2:
        raise ValueError(f'AI 提示词配置 {name}.temperature 必须在 0～2 之间')
    num_predict = section.get('num_predict', 512)
    if type(num_predict) is not int or not 64 <= num_predict <= 32768:
        raise ValueError(f'AI 提示词配置 {name}.num_predict 必须为 64～32768 之间的整数')
    return {
        'version': version.strip(),
        'system_prompt': prompt,
        'output_schema': copy.deepcopy(schema),
        'temperature': float(temperature),
        'num_predict': num_predict,
    }


def load_ai_prompts(path=None):
    """Load prompt & schema config. User override file takes precedence over built-in defaults."""
    if path is not None:
        target = Path(path)
    else:
        override = user_prompts_path()
        target = override if override.is_file() else _builtin_prompts_path()
    try:
        raw = target.read_text(encoding='utf-8-sig')
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise ValueError(f'无法读取 AI 提示词配置文件 {target}：{exc}') from exc
    if not isinstance(data, dict):
        raise ValueError(f'AI 提示词配置文件 {target} 必须是 JSON 对象')
    return {
        'source_path': str(target),
        'list_screen': _validate_section(data, 'list_screen'),
        'jd_score': _validate_section(data, 'jd_score'),
    }


def default_ai_prompts():
    return load_ai_prompts(_builtin_prompts_path())
