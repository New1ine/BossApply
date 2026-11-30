"""Desktop analysis settings and unified rule resolution, without model/schema runtime."""
import copy
import re
from urllib.parse import urlsplit

from ..job_rules import _bool, _number, _text, JobRuleSettings

DEFAULT_ANALYSIS = {'base_url': 'http://127.0.0.1:11434', 'model': '', 'check_limit': 20,
                    'connect_timeout': 3, 'check_timeout': 5, 'timeout': 180,
                    'num_ctx': 32768, 'num_predict': 4096, 'think': False,
                    'max_response_bytes': 1048576}

_HARD_PATTERNS = (
    r'必须', r'一定要', r'硬性', r'不要', r'不能', r'不接受', r'拒绝', r'排除',
    r'严禁', r'禁止', r'只接受', r'只看', r'非.{1,20}不可', r'不可', r'切忌', r'避开', r'别投',
)
_PREFERENCE_PATTERNS = (
    r'最好', r'优先', r'加分', r'希望', r'更好', r'倾向', r'偏好', r'可选',
)
_HARD_RE = re.compile('|'.join(_HARD_PATTERNS))
_PREFERENCE_RE = re.compile('|'.join(_PREFERENCE_PATTERNS))
_MODALITY_SPLIT_RE = re.compile(
    r'[，,]\s*(?=(?:' + '|'.join(_HARD_PATTERNS + _PREFERENCE_PATTERNS) + r'))'
)
_LIST_PREFIX_RE = re.compile(r'^\s*(?:\d+[.、)）]|[-*•·])\s*')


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


def parse_expectations(text, *, existing_ids=()):
    """Split free-text expectations into deterministic, sourced clauses.

    Preserves exact source_text for every clause and distinguishes:
    - hard (must/forbid): independent veto capability, critical=True
    - preference (prefer/bonus): soft points, critical=False
    - main (target role / core condition): core pool, critical=True
    """
    raw = (text or '').strip()
    if not raw:
        return []
    clauses = []
    for segment in re.split(r'[\r\n。；;!！]+', raw):
        cleaned = _LIST_PREFIX_RE.sub('', segment).strip()
        if not cleaned:
            continue
        for part in _MODALITY_SPLIT_RE.split(cleaned):
            clause = part.strip(' ，,、')
            if clause:
                clauses.append(clause)
    if not clauses:
        return []

    used = set(existing_ids)
    parsed = []
    single_plain_main = (
        not existing_ids and len(clauses) == 1
        and not _HARD_RE.search(clauses[0])
        and not _PREFERENCE_RE.search(clauses[0])
    )
    seq = 1
    for clause in clauses:
        if _HARD_RE.search(clause):
            category, weight, critical = 'hard', 1.0, True
        elif _PREFERENCE_RE.search(clause):
            category, weight, critical = 'preference', 0.5, False
        else:
            category, weight, critical = 'main', 1.0, True
        if single_plain_main:
            rule_id = 'USER_EXPECTATIONS'
        else:
            while f'EXP_{seq}' in used:
                seq += 1
            rule_id = f'EXP_{seq}'
            seq += 1
        used.add(rule_id)
        parsed.append({
            'id': rule_id,
            'category': category,
            'description': clause,
            'weight': weight,
            'critical': critical,
            'source_text': clause,
        })
    return parsed


def resolved_rules(value):
    """Unified, idempotent rule resolution shared by desktop, trial, evaluation, and offline scoring.

    Never silently overwrites structured rules when expectations text is also present;
    merges sourced clauses from expectations alongside existing structured rules.
    """
    if isinstance(value, JobRuleSettings):
        value = value.to_dict()
    settings = JobRuleSettings.from_dict(value).to_dict()
    existing = list(settings['rules'])
    if settings['expectations'].strip():
        existing_ids = {rule['id'] for rule in existing}
        existing_keys = {(rule['category'], rule['description'].strip()) for rule in existing}
        for clause in parse_expectations(settings['expectations'], existing_ids=existing_ids):
            key = (clause['category'], clause['description'].strip())
            if key in existing_keys:
                continue
            existing_keys.add(key)
            existing.append({k: clause[k] for k in ('id', 'category', 'description', 'weight', 'critical')})
    settings['rules'] = existing
    return JobRuleSettings.from_dict(settings)
