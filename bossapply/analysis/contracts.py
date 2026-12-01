"""Fixed analysis contract, input validation and literal JD grounding."""
import copy
from dataclasses import dataclass
import json
import re

from jsonschema import Draft202012Validator


class AnalysisError(RuntimeError):
    code = 'analysis_error'


class InputError(AnalysisError):
    code = 'invalid_input'


class OutputError(AnalysisError):
    code = 'invalid_output'


ID = {'type': 'string', 'minLength': 1, 'maxLength': 128, 'pattern': r'^[A-Za-z0-9][A-Za-z0-9_.:-]*$'}
TEXT = {'type': 'string', 'maxLength': 4000}
ANALYSIS_SCHEMA = {
    '$schema': 'https://json-schema.org/draft/2020-12/schema',
    'type': 'object', 'additionalProperties': False,
    'required': ['schema_version', 'job_id', 'results'],
    'properties': {
        'schema_version': {'const': '1.0'},
        'job_id': ID,
        'results': {
            'type': 'array', 'minItems': 1, 'maxItems': 64,
            'items': {
                'type': 'object', 'additionalProperties': False,
                'required': ['rule_id', 'status', 'reason', 'evidence'],
                'properties': {
                    'rule_id': ID,
                    'status': {'enum': ['match', 'partial', 'mismatch', 'unknown']},
                    'reason': {'type': 'string', 'minLength': 1, 'maxLength': 240},
                    'evidence': {
                        'type': 'array', 'maxItems': 6,
                        'items': {
                            'type': 'object', 'additionalProperties': False,
                            'required': ['quote', 'employer_requirement'],
                            'properties': {
                                'quote': {'type': 'string', 'minLength': 1, 'maxLength': 2000},
                                'employer_requirement': {'enum': ['required', 'preferred', 'unspecified']},
                            },
                        },
                    },
                },
            },
        },
    },
}
RULES_SCHEMA = {
    'type': 'array', 'minItems': 1, 'maxItems': 64,
    'items': {
        'type': 'object', 'additionalProperties': False,
        'required': ['id', 'category', 'description'],
        'properties': {
            'id': ID, 'category': {'enum': ['hard', 'main', 'preference']},
            'description': {'type': 'string', 'minLength': 1, 'maxLength': 1000},
            'weight': {'type': 'number', 'minimum': .000001, 'maximum': 1000000},
            'critical': {'type': 'boolean'},
        },
    },
}
JOB_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'required': ['id', 'jd'],
    'properties': {
        'id': ID,
        'title': {'type': 'string', 'maxLength': 500},
        'company': {'type': 'string', 'maxLength': 500},
        'salary': {'type': 'string', 'maxLength': 200},
        'requirements': {'type': 'array', 'maxItems': 128,
                         'items': {'type': 'string', 'maxLength': 500}},
        'jd': {'type': 'string', 'minLength': 1, 'maxLength': 80000},
        'read_status': {'enum': ['complete', 'provided']},
    },
}
LIST_SCREEN_SCHEMA = {
    '$schema': 'https://json-schema.org/draft/2020-12/schema',
    'type': 'object', 'additionalProperties': False,
    'required': ['decision', 'reason'],
    'properties': {
        'decision': {'enum': ['skip', 'inspect_jd', 'direct_apply']},
        'reason': {'type': 'string', 'minLength': 1, 'maxLength': 160},
    },
}
SCORE_SCHEMA = {
    '$schema': 'https://json-schema.org/draft/2020-12/schema',
    'type': 'object', 'additionalProperties': False,
    'required': ['score', 'reason'],
    'properties': {
        'score': {'type': 'number', 'minimum': 0, 'maximum': 100},
        'reason': {'type': 'string', 'minLength': 1, 'maxLength': 240},
    },
}


def strict_json(raw):
    """Reject duplicate keys and nonstandard NaN/Infinity rather than repair JSON."""
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('JSON 含重复字段')
            result[key] = value
        return result

    def invalid_constant(_value):
        raise ValueError('JSON 含非有限数字')

    return json.loads(raw, object_pairs_hook=object_pairs, parse_constant=invalid_constant)


def validate_schema(value, schema, error_type, label):
    error = next(Draft202012Validator(schema).iter_errors(value), None)
    if error is not None:
        path = '.'.join(map(str, error.absolute_path)) or '<root>'
        # Do not echo personal data or arbitrary model output in errors.
        raise error_type(f'{label} {path} 不满足 {error.validator} 约束')


@dataclass(frozen=True)
class AnalysisRequest:
    rules: tuple
    job: dict

    @classmethod
    def from_data(cls, *data):
        if len(data) == 2:
            rules, job = data
        elif len(data) == 3:
            # Read compatibility only: discard the old personal input.
            _, rules, job = data
        else:
            raise InputError('分析只接受岗位规则和 JD')
        validate_schema(rules, RULES_SCHEMA, InputError, '规则')
        validate_schema(job, JOB_SCHEMA, InputError, '职位')
        if any(not rule['description'].strip() for rule in rules) or not job['jd'].strip():
            raise InputError('规则描述和 JD 不能为空白')
        ids = [rule['id'] for rule in rules]
        if any(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]*', value) is None for value in [job['id'], *ids]):
            raise InputError('职位和规则 ID 不能含空白或控制字符')
        if len(set(ids)) != len(ids):
            raise InputError('规则 ID 必须唯一且稳定')
        # Task-2 files without these optional fields remain valid. Use the same
        # semantic checks as persisted rules, but do not add scoring metadata to
        # the model's task-2 input automatically.
        from ..job_rules import JobRule, RuleConfigError
        try:
            for rule in rules:
                JobRule.from_dict(rule)
        except RuleConfigError as exc:
            raise InputError(str(exc)) from exc
        normalized_job = {'title': '', 'company': '', 'salary': '', 'requirements': [],
                          'read_status': 'provided', **job}
        try:
            json.dumps([rules, normalized_job], ensure_ascii=False, allow_nan=False).encode('utf-8')
        except (ValueError, UnicodeError) as exc:
            raise InputError('输入必须是有效的 UTF-8 JSON') from exc
        return cls(tuple(copy.deepcopy(rules)), copy.deepcopy(normalized_job))


def saved_job(document):
    """Accept a canonical job or the existing collector's result/summary JSON."""
    if not isinstance(document, dict):
        raise InputError('职位文件必须是 JSON 对象')
    if 'result' in document:
        document = document['result']
    if not isinstance(document, dict):
        raise InputError('采集报告缺少职位结果')
    if 'collection_id' not in document:
        return document
    if document.get('status') != 'complete':
        raise InputError('只分析已确认完整的采集结果；缺失、失败或不确定的 JD 不进入模型')

    def field(name, empty):
        value = document.get(name)
        if not isinstance(value, dict) or value.get('status') != 'complete':
            return empty
        return value.get('value', empty)

    return {'id': document['collection_id'], 'title': field('title', ''), 'company': field('company', ''),
            'salary': field('salary', ''), 'requirements': field('requirements', []),
            'jd': document.get('jd'), 'read_status': 'complete'}


def validate_analysis(value, request):
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
    except (ValueError, UnicodeError) as exc:
        raise OutputError('模型结果不是有效的 UTF-8 JSON') from exc
    validate_schema(value, ANALYSIS_SCHEMA, OutputError, '模型结果')
    if value['job_id'] != request.job['id']:
        raise OutputError('模型结果的职位 ID 与当前职位不一致')
    expected = [rule['id'] for rule in request.rules]
    actual = [row['rule_id'] for row in value['results']]
    if len(actual) != len(set(actual)) or set(actual) != set(expected):
        raise OutputError('规则结果必须与输入 ID 一一对应，不得重复、遗漏或新增')
    for row in value['results']:
        if not row['reason'].strip():
            raise OutputError('原因不能为空白')
        if row['status'] != 'unknown' and not row['evidence']:
            raise OutputError('非未知判断必须提供 JD 原文依据')
        seen = set()
        for item in row['evidence']:
            quote = item['quote']
            if not quote.strip() or quote not in request.job['jd']:
                raise OutputError('引用依据不是当前 JD 的逐字原文')
            if quote in seen:
                raise OutputError('同一规则不能重复或以不同要求类型引用同一段原文')
            seen.add(quote)
    rows = {row['rule_id']: row for row in value['results']}
    return {**copy.deepcopy(value), 'results': [copy.deepcopy(rows[rule_id]) for rule_id in expected]}


def validate_list_screen(value, *, schema=None):
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
    except (ValueError, UnicodeError) as exc:
        raise OutputError('粗筛结果不是有效的 UTF-8 JSON') from exc
    validate_schema(value, schema or LIST_SCREEN_SCHEMA, OutputError, '列表粗筛结果')
    if not value['reason'].strip():
        raise OutputError('粗筛原因不能为空白')
    return {'decision': value['decision'], 'reason': value['reason'].strip()}


def validate_score_result(value, *, schema=None):
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
    except (ValueError, UnicodeError) as exc:
        raise OutputError('打分结果不是有效的 UTF-8 JSON') from exc
    validate_schema(value, schema or SCORE_SCHEMA, OutputError, '打分结果')
    score = value['score']
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        raise OutputError('模型返回的分数必须是 0～100 的数字')
    reason = value['reason'].strip()
    if not reason:
        raise OutputError('打分理由不能为空白')
    return {'score': round(float(score), 1), 'reason': reason}
