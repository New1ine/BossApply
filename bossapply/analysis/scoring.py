"""Deterministic offline scoring of validated task-2 results. No model or ADB."""
from dataclasses import asdict
from decimal import Decimal, ROUND_HALF_UP, localcontext
import hashlib
import json

from ..job_rules import JobRuleSettings, RuleConfigError
from ..engine.job_filters import effective_filters, normalize_filters, reverse_keyword_result
from .contracts import AnalysisRequest, InputError, validate_analysis
from .settings import resolved_rules


def _decimal(value):
    return Decimal(str(value))


def _display(value):
    with localcontext() as context:
        context.prec = 40
        return float(value.quantize(Decimal('.0001'), rounding=ROUND_HALF_UP))


def analysis_binding(settings, job, *, prompt_version=None, model=None):
    """Bind an analysis result to JD text, rule semantics, prompt version, and model.

    Excludes rule weights, critical flags, partial_credit, and pass_threshold so
    changing scoring policy alone still permits deterministic offline rescoring.
    """
    try:
        resolved = resolved_rules(settings)
        request = AnalysisRequest.from_data(resolved.analysis_rules(), job)
    except (RuleConfigError, ValueError) as exc:
        raise InputError(str(exc)) from exc
    payload = {
        'jd': request.job['jd'],
        'rules': [{'id': rule.id, 'category': rule.category, 'description': rule.description}
                  for rule in resolved.rules],
    }
    if prompt_version is not None:
        payload['prompt_version'] = prompt_version
    if model is not None:
        payload['model'] = model
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False).encode('utf-8')).hexdigest()
    return {'semantic_digest': digest, 'prompt_version': prompt_version, 'model': model}


def score_project_config(config, job, analysis, *, binding=None):
    """Offline scoring with desktop-effective rules, even when AI is off."""
    if not isinstance(config, dict) or not isinstance(config.get('filters', {}), dict):
        raise InputError('项目配置和筛选设置必须为对象')
    try:
        settings = resolved_rules(config.get('ai', {}))
    except RuleConfigError as exc:
        raise InputError(str(exc)) from exc
    return score_job(settings, job, analysis,
                     filters=config.get('filters', {}), binding=binding)


def evaluate_model_score(score_result, pass_threshold):
    """Evaluate direct model score (0..100) against configured pass_threshold."""
    if not isinstance(score_result, dict) or 'score' not in score_result:
        raise InputError('打分结果缺少 score 字段')
    score = float(score_result['score'])
    threshold = float(pass_threshold)
    threshold_met = score >= threshold
    decision = 'pass' if threshold_met else 'skip'
    label = '通过' if threshold_met else '跳过'
    reason = str(score_result.get('reason') or '').strip()
    return {
        'schema_version': '2.0',
        'score_kind': 'direct_model_score',
        'scoring_version': 'direct-v1',
        'decision': decision,
        'decision_label': label,
        'score': round(score, 1),
        'max_score': 100,
        'pass_threshold': threshold,
        'threshold_met': threshold_met,
        'reason': reason,
        'reasons': [reason] if reason else [],
        'vetoes': [],
        'pending_rules': [],
    }


def score_job(settings, job, analysis, *, filters=None, binding=None):
    """Return pass/skip/review, never a delivery command or probability.

    Unknowns score zero and retain their full denominator weight. All configured
    soft rules share the criteria pool. User hard rules do not earn points.
    Employer wording remains evidence metadata; it cannot silently promote a user
    preference to a hard rule. Configure a must-pass condition as category=hard.
    """
    try:
        settings = resolved_rules(settings)
        if not any(rule.category == 'main' for rule in settings.rules):
            raise InputError('评分至少需要一条主要匹配条件；不会仅凭偏好生成通过结果')
        request = AnalysisRequest.from_data(settings.analysis_rules(), job)
        analysis = validate_analysis(analysis, request)
        filters = effective_filters(normalize_filters(effective_filters(
            {} if filters is None else filters, ai_enabled=True)), ai_enabled=True)
    except (RuleConfigError, ValueError) as exc:
        raise InputError(str(exc)) from exc
    if binding is not None:
        if not isinstance(binding, dict) or not isinstance(binding.get('semantic_digest'), str):
            raise InputError('结果版本绑定格式无效')
        expected_binding = analysis_binding(
            settings, request.job,
            prompt_version=binding.get('prompt_version'),
            model=binding.get('model'),
        )
        if binding['semantic_digest'] != expected_binding['semantic_digest']:
            raise InputError('旧分析结果与当前 JD、规则含义、提示或模型版本不匹配，不能直接重算；仅权重或阈值变化允许直接重算')
    else:
        expected_binding = analysis_binding(settings, request.job)
    rows = {row['rule_id']: row for row in analysis['results']}
    policy = settings.scoring
    with localcontext() as context:
        context.prec = 40
        denominator = sum((_decimal(rule.weight) for rule in settings.rules if rule.category != 'hard'), Decimal(0))
        pool = Decimal(100)
        earned_weight = Decimal(0)
        known_weight = Decimal(0)
        unknown_weight = Decimal(0)
        details, vetoes, pending = [], [], []
        hard_filters = []
        for name, check in (('reverse_keywords', reverse_keyword_result),):
            check_result = check(filters, request.job)
            item = {'rule_id': None, 'filter': name, 'sources': ['legacy_filter'], 'reason': check_result.reason}
            hard_filters.append({'filter': name, 'status': check_result.status, 'reason': check_result.reason})
            if check_result.status == 'mismatch':
                vetoes.append(item)
            # Unknown list metadata is diagnostic only. Only explicitly
            # configured core rules can block a pass for missing information.
        for rule in settings.rules:
            row = rows[rule.id]
            status = row['status']
            sources = ['user_hard'] if rule.category == 'hard' else []
            factor = {'match': Decimal(1), 'partial': _decimal(policy.partial_credit),
                      'mismatch': Decimal(0), 'unknown': Decimal(0)}[status]
            maximum = Decimal(0) if rule.category == 'hard' else pool * _decimal(rule.weight) / denominator
            points = maximum * factor
            if rule.category != 'hard':
                earned_weight += _decimal(rule.weight) * factor
                if status == 'unknown':
                    unknown_weight += _decimal(rule.weight)
                else:
                    known_weight += _decimal(rule.weight)
            if sources and status == 'mismatch':
                vetoes.append({'rule_id': rule.id, 'sources': sources, 'reason': row['reason']})
            elif (sources and status in ('partial', 'unknown')) or (rule.critical and status == 'unknown'):
                pending.append({'rule_id': rule.id, 'status': status, 'reason': row['reason'],
                                'sources': sources or ['critical_unknown']})
            details.append({**row, 'category': rule.category, 'weight': rule.weight, 'critical': rule.critical,
                            'factor': float(factor), 'max_points': _display(maximum), 'points': _display(points)})
        criteria_score = pool * earned_weight / denominator
        total = criteria_score
        threshold_met = total >= _decimal(policy.pass_threshold)
        if vetoes:
            decision, label = 'skip', '跳过'
            reasons = ['存在明确硬性冲突，匹配分不能抵消：' + '、'.join(item['rule_id'] or item['filter'] for item in vetoes)]
        elif pending:
            decision, label = 'review', '不自动放行'
            reasons = ['硬性条件尚未完全确认或关键条件未知：' + '、'.join(item['rule_id'] or item['filter'] for item in pending)]
        elif threshold_met:
            decision, label = 'pass', '通过'
            reasons = ['没有硬性冲突或待确认的关键条件，规则匹配分达到设定阈值']
        else:
            decision, label = 'skip', '跳过'
            reasons = ['规则匹配分低于设定阈值；未知项计零分并保留在分母中']
        fingerprint = hashlib.sha256(json.dumps(
            {'settings': settings.to_dict(), 'job': request.job, 'analysis': analysis,
             'filters': filters},
            ensure_ascii=False, sort_keys=True, allow_nan=False).encode('utf-8')).hexdigest()
        return {
            'schema_version': '1.0', 'job_id': request.job['id'], 'score_kind': 'rule_match_points',
            'scoring_version': '2.0',
            'threshold_validation_required': True,
            'warnings': ['当前为纯用户规则 100 分制；评分或规则含义变化后，阈值需要重新验证，旧阈值未校准。'],
            'decision': decision, 'decision_label': label, 'reasons': reasons,
            'score': _display(total), 'unrounded_score': str(total), 'max_score': 100,
            'criteria_score': _display(criteria_score),
            'pass_threshold': policy.pass_threshold, 'threshold_met': threshold_met,
            'policy': asdict(policy), 'total_weight': float(denominator),
            'known_weight': float(known_weight), 'unknown_weight': float(unknown_weight),
            'known_weight_ratio': _display(known_weight / denominator),
            'unknown_rule_ids': [row['rule_id'] for row in analysis['results'] if row['status'] == 'unknown'],
            'vetoes': vetoes, 'pending_rules': pending, 'hard_filters': hard_filters,
            'rules': details,
            'semantic_binding': expected_binding,
            'input_fingerprint': fingerprint,
        }
