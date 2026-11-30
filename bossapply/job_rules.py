"""Versioned job conditions and scoring configuration; standard library only.

This module can be imported during legacy configuration loading without importing
the model adapter, JSON Schema runtime or any new delivery behavior.
"""
import copy
from dataclasses import asdict, dataclass, field, fields
from decimal import Decimal, localcontext
import math
import re


class RuleConfigError(ValueError):
    pass


def _object(value, allowed, label):
    if not isinstance(value, dict) or set(value) - set(allowed):
        raise RuleConfigError(f'{label}必须是对象，且只能包含已定义字段')


def _bool(value, label):
    if isinstance(value, str) and value.strip().lower() in ('true', 'false'):
        value = value.strip().lower() == 'true'
    if type(value) is not bool:
        raise RuleConfigError(f'{label}必须为布尔值')
    return value


def _text(value, label, maximum, *, blank=True):
    if not isinstance(value, str) or '\0' in value or len(value) > maximum:
        raise RuleConfigError(f'{label}必须是长度不超过 {maximum} 的文本')
    try:
        value.encode('utf-8')
    except UnicodeError as exc:
        raise RuleConfigError(f'{label}必须是有效 UTF-8 文本') from exc
    if not blank and not value.strip():
        raise RuleConfigError(f'{label}不能为空白')
    return value


def _number(value, label, minimum, maximum, *, exclusive_min=False):
    if type(value) not in (int, float):
        raise RuleConfigError(f'{label}必须为有限数字，不能使用布尔值或文本')
    try:
        valid = math.isfinite(value) and minimum <= value <= maximum
    except OverflowError:
        valid = False
    if not valid or (exclusive_min and value == minimum):
        raise RuleConfigError(f'{label}超出允许范围')
    return float(value)


@dataclass(frozen=True)
class JobRule:
    id: str
    category: str
    description: str
    weight: float
    critical: bool

    @classmethod
    def from_dict(cls, value):
        _object(value, ('id', 'category', 'description', 'weight', 'critical'), '求职规则')
        rule_id = _text(value.get('id'), '规则 ID', 128, blank=False)
        if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]*', rule_id) is None:
            raise RuleConfigError('规则 ID 必须是稳定的字母、数字或 _ . : - 组合')
        category = value.get('category')
        if category not in ('hard', 'main', 'preference'):
            raise RuleConfigError('规则类别必须是 hard、main 或 preference')
        weight = _number(value.get('weight', .25 if category == 'preference' else 1),
                         '规则权重', .000001, 1000000)
        critical = _bool(value.get('critical', category != 'preference'), '关键条件标记')
        if category == 'hard' and not critical:
            raise RuleConfigError('硬性条件不能取消关键条件标记')
        return cls(rule_id, category, _text(value.get('description'), '规则描述', 1000, blank=False),
                   weight, critical)

    def analysis_dict(self):
        """The model receives meaning and IDs, never scoring weights/policy."""
        return {key: getattr(self, key) for key in ('id', 'category', 'description')}


@dataclass(frozen=True)
class ScoringPolicy:
    pass_threshold: float = 70
    partial_credit: float = .5

    def __post_init__(self):
        _number(self.pass_threshold, 'pass_threshold', 0, 100)
        _number(self.partial_credit, 'partial_credit', 0, 1)
        if self.partial_credit >= 1:
            raise RuleConfigError('部分符合的系数必须小于 1')
        if not 0 < self.pass_threshold <= 100:
            raise RuleConfigError('通过阈值必须大于零且不超过 100')

    @classmethod
    def from_dict(cls, value):
        old_fields = ('criteria_max', 'keyword_max', 'keyword_points_per_match')
        _object(value, (*old_fields, *(f.name for f in fields(cls))), '评分设置')
        # Read-only legacy migration. Removed fields never survive serialization
        # and never participate in the current scoring policy.
        for key in old_fields:
            if key in value:
                _number(value[key], key, 0, 100)
        if 'criteria_max' in value or 'keyword_max' in value:
            modern = value.get('criteria_max', 100) == 100 and value.get('keyword_max', 0) == 0
            low = value.get('criteria_max', 100 if modern else 95)
            high = value.get('keyword_max', 0 if modern else 5)
            with localcontext() as context:
                context.prec = 40
                if low <= 0 or Decimal(str(low)) + Decimal(str(high)) != Decimal(100):
                    raise RuleConfigError('旧规则分池配置无效')
        return cls(**{key: val for key, val in value.items() if key not in old_fields})


@dataclass(frozen=True)
class JobRuleSettings:
    enabled: bool = False
    rules: tuple = ()
    scoring: ScoringPolicy = field(default_factory=ScoringPolicy)
    schema_version: int = 1
    auto_apply: bool = False
    expectations: str = ''
    list_screening: bool = False
    fast_apply_on_clear_match: bool = False

    @classmethod
    def from_dict(cls, value):
        _object(value, (*[f.name for f in fields(cls)], 'profile', 'use_profile'), 'AI 岗位规则设置')
        if type(value.get('schema_version', 1)) is not int or value.get('schema_version', 1) != 1:
            raise RuleConfigError('不支持的 AI 求职规则配置版本')
        rules = value.get('rules', [])
        if not isinstance(rules, list) or len(rules) > 64:
            raise RuleConfigError('求职规则必须为最多 64 项的数组')
        rules = tuple(JobRule.from_dict(item) for item in rules)
        if len({rule.id for rule in rules}) != len(rules):
            raise RuleConfigError('求职规则 ID 不得重复')
        # Legacy personal data is deliberately ignored and never serialized.
        return cls(enabled=_bool(value.get('enabled', False), 'AI 开关'), rules=rules,
                   scoring=ScoringPolicy.from_dict(value.get('scoring', {})),
                   auto_apply=_bool(value.get('auto_apply', False), 'AI 自动投递开关'),
                   expectations=_text(value.get('expectations', ''), '岗位预期', 1000),
                   list_screening=_bool(value.get('list_screening', False), '列表粗筛开关'),
                   fast_apply_on_clear_match=_bool(value.get('fast_apply_on_clear_match', False), '明显对口直接投递开关'))

    def to_dict(self):
        return {'schema_version': self.schema_version, 'enabled': self.enabled, 'auto_apply': self.auto_apply,
                'expectations': self.expectations,
                'list_screening': self.list_screening,
                'fast_apply_on_clear_match': self.fast_apply_on_clear_match,
                'rules': [asdict(rule) for rule in self.rules],
                'scoring': asdict(self.scoring)}

    def analysis_rules(self):
        return [rule.analysis_dict() for rule in self.rules]



def normalize_rule_settings(value):
    """Old task-2 rules gain defaults; rule presence never enables AI."""
    return JobRuleSettings.from_dict(copy.deepcopy(value)).to_dict()


