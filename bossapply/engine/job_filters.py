"""Shared pure job filters; no device or model operations."""
import copy
from dataclasses import dataclass
from decimal import Decimal
import math
import re
import unicodedata


KEYWORD_SCOPES = (("", "岗位名称"), ("require_", "岗位要求"))
WORKDAYS_PER_MONTH = Decimal('20')  # 5-day workweek clean conversion: 1K/month = 50 yuan/day


def daily_to_monthly_k(daily_yuan):
    return round(float(Decimal(str(daily_yuan)) * WORKDAYS_PER_MONTH / Decimal('1000')), 1)


def monthly_k_to_daily(monthly_k):
    return int(round(float(Decimal(str(monthly_k)) * Decimal('1000') / WORKDAYS_PER_MONTH)))


DEFAULT_FILTERS = {
    'exclude_enabled': False, 'exclude_keywords': [],
    'include_enabled': False, 'include_keywords': [],
    'require_exclude_enabled': False, 'require_exclude_keywords': [],
    'require_include_enabled': False, 'require_include_keywords': [],
    'min_daily_salary': 100.0, 'min_monthly_salary_k': 3.0,
    'max_daily_salary': None, 'max_monthly_salary_k': None,
    'allow_negotiable_salary': True,
}
NEGOTIABLE_SALARY = re.compile(r"(?:(?:薪资|薪酬|工资|待遇)\s*:?\s*)?面议")
SALARY_FORMAT = re.compile(
    r"(?P<low>[0-9]+(?:\.[0-9]+)?)(?:\s*[-~−–—至]\s*(?P<high>[0-9]+(?:\.[0-9]+)?))?"
    r"\s*(?:(?P<daily>元\s*/\s*天)|K(?:\s*·\s*[0-9]+\s*薪)?)", re.IGNORECASE)


def normalize_filters(value):
    if not isinstance(value, dict):
        raise ValueError('筛选设置必须是对象')
    result = copy.deepcopy(value)

    def boolean(value, label):
        if isinstance(value, str) and value.strip().lower() in ('true', 'false'):
            value = value.strip().lower() == 'true'
        if type(value) is not bool:
            raise ValueError(f'{label}必须是布尔值')
        return value

    result['allow_negotiable_salary'] = boolean(result.get('allow_negotiable_salary', True), '允许面议')
    for kind, label in (('exclude', '岗位名称反向筛选'), ('include', '岗位名称正向筛选'),
                        ('require_exclude', '岗位要求反向筛选'), ('require_include', '岗位要求正向筛选')):
        result[kind + '_enabled'] = boolean(result.get(kind + '_enabled', False), label)
        words = result.get(kind + '_keywords', [])
        if not isinstance(words, list):
            raise ValueError(f'{label}关键词必须是文本列表')
        unique = {}
        for word in words:
            if not isinstance(word, str) or '\0' in word:
                raise ValueError(f'{label}关键词必须是有效文本')
            try:
                word.encode('utf-8')
            except UnicodeError as exc:
                raise ValueError(f'{label}关键词包含无效字符') from exc
            word = word.strip()
            if word:
                unique.setdefault(word.casefold(), word)
        result[kind + '_keywords'] = list(unique.values())
    for key, label in (('min_daily_salary', '最低日薪'), ('min_monthly_salary_k', '最低月薪'),
                       ('max_daily_salary', '最高日薪'), ('max_monthly_salary_k', '最高月薪')):
        value = result.get(key)
        if value is None or isinstance(value, str) and not value.strip():
            result[key] = None
            continue
        try:
            if isinstance(value, bool):
                raise ValueError
            number = float(value)
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError(f'{label}必须是有效数字') from exc
        if not math.isfinite(number) or number <= 0:
            raise ValueError(f'{label}超出允许范围')
        result[key] = number
    for low, high, label in (('min_daily_salary', 'max_daily_salary', '日薪'),
                             ('min_monthly_salary_k', 'max_monthly_salary_k', '月薪')):
        if result[low] is not None and result[high] is not None and result[low] > result[high]:
            raise ValueError(f'最高{label}不能低于最低{label}')
    return result


def matching_keyword(keywords, texts):
    texts = tuple(text.casefold() for text in texts)
    for keyword in keywords:
        keyword = keyword.strip()
        folded = keyword.casefold()
        if folded and any(folded in text for text in texts):
            return keyword
    return None


def effective_filters(filters, *, ai_enabled=False):
    """Select active conditions without changing either mode's saved settings.

    AI uses only reverse list exclusions. Salary expectations must be explicit
    user rules, and legacy positive groups have no role in AI analysis/scoring.
    """
    if not isinstance(filters, dict):
        raise ValueError('筛选设置必须是对象')
    if not ai_enabled:
        return copy.deepcopy(filters)
    return {key: copy.deepcopy(filters[key]) for prefix, _ in KEYWORD_SCOPES
            for key in (prefix + 'exclude_enabled', prefix + 'exclude_keywords') if key in filters}


def list_skip_reason(filters, card, *, ai_enabled=False):
    active = effective_filters(filters, ai_enabled=ai_enabled)
    if ai_enabled:
        salary = salary_result(filters, card)
        if salary.status == 'mismatch':
            return salary.reason
        result = reverse_keyword_result(active, card)
        # Missing list tags or missing list salary are not evidence of a conflict
        # and must not prevent collecting the full JD.
        return result.reason if result.status == 'mismatch' else None
    reason = keyword_skip_reason(active, card)
    if reason:
        return reason
    result = salary_result(active, card)
    return result.reason if result.status != 'match' else None


def keyword_skip_reason(filters, card):
    """Original legacy behavior, including the positive keyword gate."""
    values = ((card['title'],), card.get('requirements', ()))
    include_labels, include_matched = [], False
    for (prefix, label), texts in zip(KEYWORD_SCOPES, values):
        if filters.get(f'{prefix}exclude_enabled'):
            matched = matching_keyword(filters.get(f'{prefix}exclude_keywords', []), texts)
            if matched is not None:
                return f'{label}命中反向关键词「{matched}」'
        if filters.get(f'{prefix}include_enabled'):
            include_labels.append(label)
            include_matched = include_matched or matching_keyword(filters.get(f'{prefix}include_keywords', []), texts) is not None
    if include_labels and not include_matched:
        return f"{'和'.join(include_labels)}未命中正向关键词"
    return None


@dataclass(frozen=True)
class FilterResult:
    status: str
    reason: str = ''


def reverse_keyword_result(filters, card):
    values = ((card['title'],), card.get('requirements', ()))
    unknown = None
    for (prefix, label), texts in zip(KEYWORD_SCOPES, values):
        if not filters.get(f'{prefix}exclude_enabled'):
            continue
        words = filters.get(f'{prefix}exclude_keywords', [])
        if not words:
            continue
        matched = matching_keyword(words, texts)
        if matched is not None:
            return FilterResult('mismatch', f'{label}命中反向关键词「{matched}」')
        if not texts or not any(text.strip() for text in texts):
            unknown = FilterResult('unknown', f'{label}未知，无法核对反向关键词')
    return unknown or FilterResult('match')


def salary_result(filters, card):
    salary = unicodedata.normalize('NFKC', card.get('salary') or '').strip()
    if NEGOTIABLE_SALARY.fullmatch(salary):
        return FilterResult('match') if filters.get('allow_negotiable_salary', True) else FilterResult('mismatch', '薪资面议，未勾选允许面议')
    daily = (filters.get('min_daily_salary'), filters.get('max_daily_salary'))
    monthly = (filters.get('min_monthly_salary_k'), filters.get('max_monthly_salary_k'))
    if all(bound is None for bound in (*daily, *monthly)):
        return FilterResult('match')
    match = SALARY_FORMAT.fullmatch(salary)
    unknown = FilterResult('unknown', '薪资未知，无法判断是否符合薪资限制')
    if match is None:
        return unknown
    low = Decimal(match['low'])
    high = Decimal(match['high']) if match['high'] is not None else low
    if low <= 0 or high < low:
        return unknown
    bounds, unit = (daily, '元/天') if match['daily'] else (monthly, 'K')
    minimum, maximum = bounds
    if minimum is not None and high < Decimal(str(minimum)):
        return FilterResult('mismatch', f'薪资上限 {high:g}{unit} 低于设定的最低 {minimum:g}{unit}')
    if maximum is not None and low > Decimal(str(maximum)):
        return FilterResult('mismatch', f'薪资下限 {low:g}{unit} 高于设定的最高 {maximum:g}{unit}')
    return FilterResult('match')
