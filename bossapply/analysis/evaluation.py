"""Saved-JD evaluation with explicit provenance and a single-use holdout.

No device/controller imports. Human annotations are never inferred from results.
The on-disk protocol prevents accidental reuse, not deliberate dataset copying.
"""
import base64
import copy
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import statistics
import time
from urllib.parse import urlsplit

from . import ollama
from .contracts import (AnalysisError, AnalysisRequest, InputError, JOB_SCHEMA,
                        saved_job, strict_json, validate_schema)
from .ollama import OllamaAnalyzer, OllamaConfig, ModelUnavailable
from .scoring import score_job
from ..job_rules import JobRuleSettings
from ..engine.job_filters import DEFAULT_FILTERS, normalize_filters, list_skip_reason


TAGS = ('misleading_title', 'synonymous_role', 'sales_disguised_as_development',
        'required_vs_preferred', 'missing_information', 'explicit_conflict', 'long_jd')
LABELS = ('愿意投', '不愿意投', '信息不足')
ISSUES = ('quote_distortion', 'profile_as_jd', 'rules_as_jd',
          'unknown_misjudgment', 'preferred_misunderstanding')
OUTCOMES = ('pass', 'skip', 'review', 'failure')


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     allow_nan=False).encode('utf-8')).hexdigest()


def read_json(path):
    try:
        return strict_json(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError, RecursionError) as exc:
        raise InputError(f'无法读取有效 JSON：{path}') from exc


def write_json(path, value, *, new=True):
    path = Path(path)
    text = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    if new:
        with path.open('x', encoding='utf-8') as file:
            file.write(text)
    else:
        # Only mutable setup/annotation files use atomic replacement.
        import tempfile
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         delete=False, prefix='.evaluation-') as file:
            temp = Path(file.name)
            file.write(text)
        try:
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def load_dataset(directory):
    data = read_json(Path(directory) / 'dataset.json')
    if data.get('schema_version') != 1 or data.get('seal') != digest(data.get('payload')):
        raise InputError('数据集快照或固定划分已改变，请保留原数据集')
    return data['payload']


def import_dataset(manifest_path, directory, *, seed='bossapply-stage2-v1'):
    manifest_path, directory = Path(manifest_path).resolve(), Path(directory)
    manifest = read_json(manifest_path)
    entries = manifest.get('samples') if isinstance(manifest, dict) else None
    if not isinstance(entries, list) or not entries:
        raise InputError('导入清单需要非空 samples 数组')
    samples, ids = [], set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise InputError('样本清单条目必须是对象')
        source = entry.get('source', {})
        if (not isinstance(source, dict) or source.get('kind') not in ('real_saved_jd', 'synthetic')
                or not isinstance(source.get('reference'), str) or not source['reference'].strip()
                or entry.get('exposure') not in ('fresh', 'previously_inspected')):
            raise InputError('每条样本必须明确来源 kind/reference 和 exposure')
        tags = entry.get('tags', [])
        if not isinstance(tags, list) or any(tag not in TAGS for tag in tags):
            raise InputError('样本覆盖标签无效')
        path = (manifest_path.parent / entry['path']).resolve()
        raw = path.read_bytes()
        if len(raw) > 1048576:
            raise InputError('单份 JD 超过 1 MiB，拒绝截断')
        if path.suffix.lower() == '.txt':
            jd = raw.decode('utf-8-sig')
            job = {'id': 'jd-' + hashlib.sha256(raw).hexdigest()[:24], 'jd': jd}
        else:
            job = saved_job(strict_json(raw.decode('utf-8-sig')))
        validate_schema(job, JOB_SCHEMA, InputError, '职位')
        if not job['jd'].strip():
            raise InputError('JD 不能为空白')
        sample_id = entry.get('id', job['id'])
        if not isinstance(sample_id, str) or not sample_id.strip() or sample_id in ids:
            raise InputError('样本 ID 必须非空且唯一')
        ids.add(sample_id)
        card = entry.get('list_card')
        card_source = 'original_list_snapshot'
        if card is None:
            card = {key: job.get(key, [] if key == 'requirements' else '')
                    for key in ('title', 'salary', 'requirements')}
            card_source = 'saved_job_metadata_proxy'
        validate_schema({'id': job['id'], 'jd': job['jd'], **card}, JOB_SCHEMA, InputError, '列表快照')
        if set(card) != {'title', 'salary', 'requirements'}:
            raise InputError('list_card 必须包含且仅包含 title/salary/requirements')
        samples.append({'id': sample_id, 'job': job, 'list_card': card,
                        'list_card_source': card_source, 'source': source,
                        'source_path': str(path), 'source_sha256': hashlib.sha256(raw).hexdigest(),
                        'exposure': entry['exposure'], 'tags': sorted(set(tags)),
                        'jd_group': digest(job['jd'])})
    # Identical JD text stays together. This is evaluation leakage prevention,
    # not company/job deduplication in delivery; no sample is discarded.
    exposed = {s['jd_group'] for s in samples if s['exposure'] == 'previously_inspected'}
    fresh = sorted({s['jd_group'] for s in samples} - exposed, key=lambda group: digest([seed, group]))
    count = max(1, math.ceil(len(fresh) * .2)) if len(fresh) >= 2 else 0
    final = set(fresh[:count])
    for sample in samples:
        sample['split'] = 'final' if sample['jd_group'] in final else 'tune'
    payload = {'created_at': now(), 'seed': seed, 'split_policy': 'grouped-sha256-20pct-v1',
               'manifest_sha256': digest(manifest), 'samples': samples}
    directory.mkdir(parents=True, exist_ok=False)
    write_json(directory / 'dataset.json', {'schema_version': 1, 'seal': digest(payload), 'payload': payload})
    write_json(directory / 'context.json', {'source': 'pending', 'reference': '', 'expectations': '',
                                           'settings': JobRuleSettings().to_dict(), 'filters': {}})
    write_json(directory / 'annotations.json', {'history': []})
    return inventory(directory)


def ensure_unfrozen(directory):
    if (Path(directory) / 'frozen.json').exists() or (Path(directory) / 'final-attempt.json').exists():
        raise InputError('最终检验方案已冻结，不能继续调参、修改上下文或人工标注')


def context_binding(context):
    settings = JobRuleSettings.from_dict(context['settings'])
    return digest({'source': context['source'], 'reference': context['reference'],
                   'expectations': context['expectations'],
                   'rules': settings.analysis_rules()})


def configure(directory, *, expectations, profile=None, rules=None, filters=None,
              source, reference, threshold=70):
    directory = Path(directory)
    ensure_unfrozen(directory)
    data = load_dataset(directory)
    if source not in ('user_provided', 'synthetic') or not reference.strip():
        raise InputError('岗位预期必须明确来源和 reference')
    if not isinstance(expectations, str) or not expectations.strip():
        raise InputError('请填写岗位预期，不使用旧实验规则作为默认值')
    # Free text is exactly one user-specified main condition. For finer scores,
    # callers can supply explicit conditions/weights; never infer new hard rules.
    if rules is None:
        rules = [{'id': 'USER_EXPECTATIONS', 'category': 'main', 'description': expectations}]
    settings = JobRuleSettings.from_dict({'rules': rules,
                                          'scoring': {'pass_threshold': threshold}})
    if not any(rule.category == 'main' for rule in settings.rules):
        raise InputError('至少需要一条主要匹配条件')
    AnalysisRequest.from_data(settings.analysis_rules(), data['samples'][0]['job'])
    context = {'source': source, 'reference': reference, 'expectations': expectations,
               'settings': settings.to_dict(),
               'filters': normalize_filters({**DEFAULT_FILTERS, **(filters or {})})}
    write_json(directory / 'context.json', context, new=False)
    return {'context_binding': context_binding(context), 'threshold_validation_required': True}


def load_context(directory):
    context = read_json(Path(directory) / 'context.json')
    if context.get('source') not in ('user_provided', 'synthetic'):
        raise InputError('缺少真实用户输入；请先填写岗位预期，旧实验不能代替')
    settings = JobRuleSettings.from_dict(context['settings'])
    if not context.get('expectations', '').strip() or not any(r.category == 'main' for r in settings.rules):
        raise InputError('岗位预期及主要匹配规则尚未配置')
    context['settings'] = settings.to_dict()
    context['filters'] = normalize_filters(context['filters'])
    return context


def annotations(directory, data, context):
    current = {}
    ids = {s['id'] for s in data['samples']}
    binding = context_binding(context)
    for row in read_json(Path(directory) / 'annotations.json')['history']:
        if (row.get('sample_id') not in ids or row.get('label') not in LABELS
                or row.get('source') != 'human' or not row.get('annotator', '').strip()):
            raise InputError('人工标签格式或来源无效，不允许模型/程序答案充当人工标签')
        current[row['sample_id']] = row
    return {key: row for key, row in current.items() if row.get('context_binding') == binding}


def annotate(directory, sample_id, label, annotator, *, reason='', issues=()):
    directory = Path(directory)
    ensure_unfrozen(directory)
    data, context = load_dataset(directory), load_context(directory)
    if sample_id not in {s['id'] for s in data['samples']} or label not in LABELS or not annotator.strip():
        raise InputError('需要有效样本 ID、人工标签和标注者；理由可留空')
    if any(issue not in ISSUES for issue in issues):
        raise InputError('人工问题标签无效')
    records = read_json(directory / 'annotations.json')
    row = {'sample_id': sample_id, 'label': label, 'source': 'human', 'annotator': annotator,
           'reason': reason, 'issues': list(issues), 'at': now(), 'context_binding': context_binding(context)}
    records['history'].append(row)
    write_json(directory / 'annotations.json', records, new=False)
    return row


def inventory(directory):
    data = load_dataset(directory)
    context = read_json(Path(directory) / 'context.json')
    labels = annotations(directory, data, context)
    return {'samples': [{'id': s['id'], 'split': s['split'], 'source': s['source'],
                          'tags': s['tags'], 'label': labels.get(s['id'], {}).get('label'),
                          'label_source': labels.get(s['id'], {}).get('source', 'unlabeled')}
                         for s in data['samples']],
            'context_source': context['source'], 'coverage': coverage(data['samples']),
            'real_quality_validation': 'not_completed'}


def coverage(samples):
    return {kind: {tag: sum(s['source']['kind'] == kind and tag in s['tags'] for s in samples)
                   for tag in TAGS} for kind in ('real_saved_jd', 'synthetic')}


def ratio(numerator, denominator):
    return {'numerator': numerator, 'denominator': denominator,
            'value': numerator / denominator if denominator else None}


def metrics(records, mode):
    matrix = {label: {outcome: 0 for outcome in OUTCOMES} for label in (*LABELS, 'unlabeled')}
    durations = []
    for row in records:
        matrix[row['label'] or 'unlabeled'][row[mode]['outcome']] += 1
        durations.append(row[mode]['elapsed_s'])
    counts = {outcome: sum(row[outcome] for row in matrix.values()) for outcome in OUTCOMES}
    wanted, unwanted, insufficient = (matrix[label] for label in LABELS)
    positives = sum(wanted.values())
    binary_selected = wanted['pass'] + unwanted['pass']
    return {'n': len(records), 'human_labeled': sum(sum(matrix[label].values()) for label in LABELS),
            'matrix': matrix, 'outcomes': counts, 'false_selected': unwanted['pass'],
            'wanted_not_selected': positives - wanted['pass'],
            'wanted_not_selected_breakdown': {k: wanted[k] for k in ('skip', 'review', 'failure')},
            'insufficient_selected': insufficient['pass'],
            'selection_rate': ratio(counts['pass'], len(records)),
            'false_selection_rate': ratio(unwanted['pass'], binary_selected),
            'precision': ratio(wanted['pass'], binary_selected),
            'recall': ratio(wanted['pass'], positives),
            'selected_without_binary_label': counts['pass'] - binary_selected,
            'elapsed_s': {'n': len(durations), 'total': sum(durations),
                          'median': statistics.median(durations) if durations else None,
                          'p95': sorted(durations)[math.ceil(len(durations) * .95) - 1] if durations else None}}


def diagnostics(raw_content, request):
    """Mechanical findings/hints only; never repair quotes or supply gold labels."""
    try:
        value = strict_json(raw_content)
    except (ValueError, TypeError, RecursionError):
        return [{'kind': 'invalid_json', 'certainty': 'structural'}]
    findings = []
    rules = json.dumps(request.rules, ensure_ascii=False)
    rows = value.get('results', []) if isinstance(value, dict) else []
    if not isinstance(rows, list):
        return [{'kind': 'invalid_results', 'certainty': 'structural'}]
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('evidence', []), list):
            continue
        if row.get('status') != 'unknown' and not row.get('evidence'):
            findings.append({'rule_id': row.get('rule_id'), 'kind': 'missing_jd_evidence', 'certainty': 'structural'})
        for evidence in row.get('evidence', []):
            quote = evidence.get('quote') if isinstance(evidence, dict) else None
            if not isinstance(quote, str) or not quote:
                continue
            if quote not in request.job['jd']:
                kind = 'rules_as_jd' if quote in rules else 'quote_distortion'
                findings.append({'rule_id': row.get('rule_id'), 'kind': kind, 'quote': quote, 'certainty': 'literal'})
            if '优先' in quote and evidence.get('employer_requirement') == 'required':
                findings.append({'rule_id': row.get('rule_id'), 'kind': 'preferred_misunderstanding',
                                 'certainty': 'hint_needs_human_review'})
        if row.get('status') in ('match', 'mismatch') and isinstance(row.get('reason'), str) and any(
                term in row['reason'] for term in ('未提及', '未提供', '未明确')):
            findings.append({'rule_id': row.get('rule_id'), 'kind': 'unknown_misjudgment',
                             'certainty': 'hint_needs_human_review'})
    return findings


def implementation():
    files = [Path(__file__), Path(ollama.__file__), Path(__file__).with_name('contracts.py'),
             Path(__file__).with_name('scoring.py'), Path(__file__).parents[1] / 'job_rules.py',
             Path(__file__).parents[1] / 'engine/job_filters.py']
    return {'files': {str(p.relative_to(Path(__file__).parents[2])): hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in files}, 'prompt_version': ollama.PROMPT_VERSION,
            'prompt_sha256': digest(ollama.SYSTEM_PROMPT), 'prompt': ollama.SYSTEM_PROMPT}


def snapshot(directory):
    return {name: digest(read_json(Path(directory) / name))
            for name in ('dataset.json', 'context.json', 'annotations.json')}


def model_metadata(analyzer):
    # /tags and /show only inspect existing models. There is no pull endpoint.
    check = analyzer.check()
    tags = analyzer._json_request('GET', '/api/tags', timeout=analyzer.config.check_timeout)
    selected = next((m for m in tags['models'] if ollama._model_key(m['name']) ==
                     ollama._model_key(analyzer.config.model)), None)
    if selected is None or not selected.get('digest'):
        raise ModelUnavailable('需要已安装模型及其摘要，不能下载模型或使用未标识的模型')
    details = analyzer._json_request('POST', '/api/show', {'model': analyzer.config.model},
                                     timeout=analyzer.config.check_timeout)
    return {'check': check, 'selected': selected, 'details': details}


def local_config(config):
    if not isinstance(config, OllamaConfig) or urlsplit(config.base_url).hostname not in ('localhost', '127.0.0.1', '::1'):
        raise InputError('独立评估仅允许本机 Ollama 服务')


def freeze(directory, config):
    local_config(config)
    directory = Path(directory)
    ensure_unfrozen(directory)
    data, context = load_dataset(directory), load_context(directory)
    labels = annotations(directory, data, context)
    final = [s for s in data['samples'] if s['split'] == 'final']
    if (not final or context['source'] != 'user_provided'
            or any(s['source']['kind'] != 'real_saved_jd' or s['id'] not in labels for s in final)):
        raise InputError('最终检验需要未暴露的真实 JD、真实用户输入和完整人工标签')
    plan = {'created_at': now(), 'snapshot': snapshot(directory), 'implementation': implementation(),
            'ollama': asdict(config), 'model': model_metadata(OllamaAnalyzer(config)),
            'final_ids': [s['id'] for s in final], 'coverage': coverage(final)}
    write_json(directory / 'frozen.json', plan)
    return {'frozen': True, 'final_n': len(final), 'plan_sha256': digest(plan)}


def evaluate(directory, output, config=None, *, split='tune', enable=False):
    run_started = time.monotonic()
    directory, output = Path(directory), Path(output)
    if not enable:
        raise InputError('评估推理默认关闭，需要显式 --enable')
    if split not in ('tune', 'final'):
        raise InputError('只能选择 tune 或 final，禁止混合检验与调参')
    data, context = load_dataset(directory), load_context(directory)
    labels = annotations(directory, data, context)
    plan = None
    if split == 'final':
        plan = read_json(directory / 'frozen.json')
        if config is not None or plan['snapshot'] != snapshot(directory) or plan['implementation'] != implementation():
            raise InputError('最终检验只能使用冻结的输入、标签、实现、提示与参数')
        config = OllamaConfig.from_dict(plan['ollama'])
        if (directory / 'final-attempt.json').exists():
            raise InputError('最终检验已使用；失败也不能重新调参后重跑同一检验集')
    else:
        ensure_unfrozen(directory)
        if config is None:
            raise InputError('调参评估需要 Ollama 配置')
    from dataclasses import replace
    local_config(config)
    config = replace(config, enabled=True)
    samples = [s for s in data['samples'] if s['split'] == split]
    if not samples:
        raise InputError('所选划分没有样本')
    output.mkdir(parents=True, exist_ok=False)
    if plan:
        write_json(directory / 'final-attempt.json', {'started_at': now(), 'output': str(output.resolve()),
                                                     'plan_sha256': digest(plan)})
    write_json(output / 'inputs.json', {'dataset_snapshot': snapshot(directory), 'context': context,
                                      'samples': samples, 'annotations': {s['id']: labels.get(s['id']) for s in samples},
                                      'ollama': asdict(config), 'implementation': implementation(), 'split': split})
    exchanges, records = [], []

    def trace(event):
        exchanges.append(event)
        with (output / 'http.jsonl').open('a', encoding='utf-8') as file:
            file.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + '\n')

    analyzer = OllamaAnalyzer(config, trace=trace)
    setup_started = time.monotonic()
    metadata, setup_error = None, None
    try:
        metadata = model_metadata(analyzer)
        if plan and metadata['selected']['digest'] != plan['model']['selected']['digest']:
            raise InputError('模型摘要与冻结版本不同，最终检验不能继续')
    except AnalysisError as exc:
        setup_error = {'code': exc.code, 'message': str(exc)}
    setup_elapsed = time.monotonic() - setup_started
    write_json(output / 'model.json', {'metadata': metadata, 'error': setup_error,
                                      'setup_elapsed_s': setup_elapsed})
    for index, sample in enumerate(samples):
        label = labels.get(sample['id'])
        row = {'sample_id': sample['id'], 'source': sample['source'], 'tags': sample['tags'],
               'list_card_source': sample['list_card_source'], 'label': label['label'] if label else None,
               'label_source': 'human' if label else 'unlabeled', 'annotation': label}
        started = time.monotonic()
        try:
            # A plain .txt is not a historical list snapshot; avoid a fictitious baseline.
            if not sample['list_card']['title']:
                raise InputError('缺少列表标题，原关键词模式不可评估')
            for prefix in ('', 'require_'):
                if context['filters'].get(prefix + 'include_enabled') and not context['filters'][prefix + 'include_keywords']:
                    raise InputError('普通模式开启正向筛选后必须填写关键词')
            reason = list_skip_reason(context['filters'], sample['list_card'])
            row['legacy'] = {'outcome': 'skip' if reason else 'pass', 'reason': reason}
        except (AnalysisError, ValueError) as exc:
            row['legacy'] = {'outcome': 'failure', 'error': str(exc)}
        row['legacy']['elapsed_s'] = time.monotonic() - started
        started, exchange_start = time.monotonic(), len(exchanges)
        request = None
        try:
            reason = list_skip_reason(context['filters'], sample['list_card'], ai_enabled=True)
            if reason:
                row['ai'] = {'outcome': 'skip', 'reason': reason, 'analysis': None, 'scoring': None}
            elif setup_error:
                row['ai'] = {'outcome': 'failure', 'error': setup_error}
            else:
                settings = JobRuleSettings.from_dict(context['settings'])
                request = AnalysisRequest.from_data(settings.analysis_rules(), sample['job'])
                analysis = analyzer.analyze(request)
                scoring = score_job(settings, sample['job'], analysis)
                row['ai'] = {'outcome': scoring['decision'], 'analysis': analysis, 'scoring': scoring}
        except AnalysisError as exc:
            row['ai'] = {'outcome': 'failure', 'error': {'code': exc.code, 'message': str(exc)}}
        row['ai']['elapsed_s'] = time.monotonic() - started
        row['ai']['diagnostics'] = []
        for event in exchanges[exchange_start:]:
            if event['path'] == '/api/chat' and request is not None:
                try:
                    response = strict_json(base64.b64decode(event['raw_response_base64']).decode('utf-8'))
                    row['ai']['diagnostics'].extend(diagnostics(response.get('message', {}).get('content'), request))
                except (ValueError, UnicodeError, AttributeError):
                    row['ai']['diagnostics'].append({'kind': 'invalid_transport_json', 'certainty': 'structural'})
        row['http_event_range'] = [exchange_start, len(exchanges)]
        # Persist every attempt before starting the next; no retries or silent omission.
        write_json(output / f'sample-{index:05d}.json', row)
        records.append(row)
    try:
        resident = analyzer._json_request('GET', '/api/ps', timeout=config.check_timeout)
    except AnalysisError as exc:
        resident = {'error': {'code': exc.code, 'message': str(exc)}}
    write_json(output / 'resident-models.json', resident)
    report = {'split': split, 'n': len(records), 'coverage': coverage(samples),
              'metrics': {mode: metrics(records, mode) for mode in ('legacy', 'ai')},
              'by_source': {kind: {mode: metrics([r for r in records if r['source']['kind'] == kind], mode)
                                   for mode in ('legacy', 'ai')} for kind in ('real_saved_jd', 'synthetic')},
              'context_source': context['source'], 'setup_error': setup_error,
              'timing': {'setup_elapsed_s': setup_elapsed, 'wall_elapsed_s': time.monotonic() - run_started,
                         'scope': 'includes model inspection and saved-JD evaluation; no phone operations'},
              'diagnostics': {kind: {'automatic_findings': sum(d['kind'] == kind for r in records for d in r['ai']['diagnostics']),
                                     'human_issue_annotations': sum(kind in (r['annotation'] or {}).get('issues', []) for r in records)}
                              for kind in ISSUES},
              'by_tag': {tag: {mode: metrics([r for r in records if tag in r['tags']], mode)
                               for mode in ('legacy', 'ai')} for tag in TAGS},
              'quality_scope': {'real_human_labeled_n': sum(r['source']['kind'] == 'real_saved_jd' and r['label'] is not None for r in records),
                                'unlabeled_n': sum(r['label'] is None for r in records),
                                'final_holdout': split == 'final',
                                'missing_real_coverage': [tag for tag, n in coverage(samples)['real_saved_jd'].items() if n == 0]},
              'threshold_validation_required': True,
              'limitations': ['非人工标注不计质量分母；信息不足与未标注选中单独计数。',
                             '误选率分母为人工二分类已标注且预测通过的数量；零分母为 null。',
                             '召回分母包含所有人工愿意投样本，待确认和失败均属于未自动选中。',
                             '耗时为保存 JD 上的程序耗时，不包含手机采集、投递；模型检查耗时另记。',
                             'saved_job_metadata_proxy 是详情元数据代理，不是原始列表重放。',
                             '诊断提示不是真实语义标签；没有自动校准阈值。']}
    write_json(output / 'report.json', report)
    lines = ['# 独立岗位筛选评估', '', f'划分：{split}；样本数：{len(records)}；岗位规则来源：{context["source"]}。', '',
             '| 模式 | 选中 | 跳过 | 待确认 | 失败 | 错选 | 人工愿意投但未选中 | 误选率 | 选中率 | 召回 |',
             '| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |']
    def display(rate):
        return f'{rate["numerator"]}/{rate["denominator"]} (' + (f'{rate["value"]:.1%})' if rate['value'] is not None else 'N/A)')
    for mode, result in report['metrics'].items():
        cells = [mode, *(str(result['outcomes'][key]) for key in OUTCOMES), str(result['false_selected']),
                 str(result['wanted_not_selected']), *(display(result[key]) for key in ('false_selection_rate', 'selection_rate', 'recall'))]
        lines.append('| ' + ' | '.join(cells) + ' |')
    lines.extend(['', *report['limitations'], '', '完整矩阵、来源/场景分组和耗时见 report.json。阈值尚未校准。'])
    (output / 'report.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return report
