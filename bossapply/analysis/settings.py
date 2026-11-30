"""Desktop analysis settings, without importing the model or schema runtime."""
import copy
from urllib.parse import urlsplit

from ..job_rules import _bool, _number, _text, JobRuleSettings

DEFAULT_ANALYSIS = {'base_url': 'http://127.0.0.1:11434', 'model': '', 'check_limit': 20,
                    'connect_timeout': 3, 'check_timeout': 5, 'timeout': 180,
                    'num_ctx': 32768, 'num_predict': 4096, 'think': False,
                    'max_response_bytes': 1048576}


def normalize_analysis(value):
    if not isinstance(value, dict) or set(value) - set(DEFAULT_ANALYSIS):
        raise ValueError('只分析设置含未知字段或不是对象')
    result = {**DEFAULT_ANALYSIS, **copy.deepcopy(value)}
    for key in ('base_url', 'model'):
        result[key] = _text(result[key], key, 500).strip()
    url = urlsplit(result['base_url'])
    if (url.scheme not in ('http', 'https') or not url.hostname
            or url.username or url.password or url.query or url.fragment
            or any(char.isspace() or ord(char) < 32 for char in result['base_url'])):
        raise ValueError('服务地址必须是不含凭证、查询参数或片段的 HTTP(S) 地址')
    _ = url.port
    for key, maximum in (('check_limit', 1000), ('num_ctx', 1048576), ('num_predict', 32768), ('max_response_bytes', 8388608)):
        val = result[key]
        if isinstance(val, str) and val.isdecimal():
            val = int(val)
        minimum = {'num_ctx': 2048, 'num_predict': 128, 'max_response_bytes': 1024}.get(key, 1)
        if type(val) is not int or not minimum <= val <= maximum:
            raise ValueError(f'{key} 必须为 {minimum}～{maximum} 的整数')
        result[key] = val
    for key in ('connect_timeout', 'check_timeout', 'timeout'):
        val = result[key]
        if isinstance(val, str):
            val = float(val)
        result[key] = _number(val, key, 0, 3600, exclusive_min=True)
    if result['num_predict'] + 1024 >= result['num_ctx']:
        raise ValueError('上下文必须为完整输入保留足够预算')
    if result['think'] is not None:
        result['think'] = _bool(result['think'], '推理模式')
    return result


def resolved_rules(value):
    settings = JobRuleSettings.from_dict(value).to_dict()
    if settings['expectations'].strip():
        settings['rules'] = [{'id': 'USER_EXPECTATIONS', 'category': 'main',
                              'description': settings['expectations']}]
    return JobRuleSettings.from_dict(settings)
