"""Readable, concise diagnostics derived from recorded events, never model input or policy."""
import base64
import json
import re


_HEADING = re.compile(
    r'^\s*(?:[一二三四五六七八九十0-9]+[、.．)）]\s*)?'
    r'(?:【|\[)?(?:岗位职责|工作职责|职位描述|工作内容|岗位要求|任职要求|任职资格|职位要求|'
    r'加分项|优先条件|福利待遇|薪资待遇|工作时间|工作地点|其他说明)(?:】|\])?(?:\s*[:：]|\s*$)')


def jd_sections(jd):
    """Lossless line/character spans for reading logs, not semantic extraction."""
    result, start, line_start, offset = [], 0, 1, 0
    title = '正文'
    for line_number, line in enumerate(jd.splitlines(keepends=True), 1):
        if _HEADING.match(line):
            if offset > start:
                result.append({'heading': title, 'start': start, 'end': offset,
                               'line_start': line_start, 'text': jd[start:offset]})
            start, line_start, title = offset, line_number, line.strip()
        offset += len(line)
    if start < len(jd):
        result.append({'heading': title, 'start': start, 'end': len(jd),
                       'line_start': line_start, 'text': jd[start:]})
    return result


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)


def _card_title(card):
    if isinstance(card, (list, tuple)) and card:
        return str(card[0])
    return str(card or '')


def _shorten(text, limit=300):
    text = str(text or '').strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + f'…（共 {len(text)} 字）'


def readable_event(kind, value):
    """Return a clean human-readable summary; analysis.jsonl always retains the full event."""
    if kind == 'workflow' and isinstance(value, str):
        return value
    if not isinstance(value, dict):
        return ''
    if kind == 'task':
        mode_map = {'delivery': '普通投递', 'ai_delivery': 'AI 投递', 'analysis': '只分析'}
        mode = mode_map.get(value.get('mode'), str(value.get('mode') or ''))
        action = '恢复任务' if value.get('resuming') else '启动任务'
        return f'{action}｜模式：{mode}'
    if kind == 'session':
        config = value.get('config', {})
        ai = config.get('ai', {})
        analysis = config.get('analysis', {})
        scoring = ai.get('scoring', {})
        lines = [
            f"模型：{analysis.get('model') or '未配置'}（服务：{analysis.get('base_url') or ''}）",
            f"通过分数：{scoring.get('pass_threshold', 65)}｜列表粗筛：{'开启' if ai.get('list_screening') else '关闭'}｜明显对口直投：{'开启' if ai.get('fast_apply_on_clear_match') else '关闭'}",
        ]
        if value.get('prompt_source'):
            lines.append(f"提示词配置：{value['prompt_source']}（打分 {value.get('jd_score_version', '')} / 粗筛 {value.get('list_screen_version', '')}）")
        if ai.get('expectations'):
            lines.append('岗位预期：' + ai['expectations'].strip().replace('\n', ' / '))
        return '\n'.join(lines)
    if kind in ('model', 'model_at_analysis'):
        check = value.get('check') or {}
        selected = value.get('selected') or {}
        details = (selected.get('details') or {}) if isinstance(selected, dict) else {}
        name = selected.get('name') or check.get('model') or '未知模型'
        params = details.get('parameter_size') or ''
        quant = details.get('quantization_level') or ''
        ver = check.get('version') or ''
        meta = ' / '.join(part for part in (params, quant, f'Ollama {ver}' if ver else '') if part)
        return f"模型就绪：{name}" + (f"（{meta}）" if meta else '')
    if kind == 'list_screen':
        result = value.get('result') or {}
        decision_map = {'skip': '跳过', 'direct_apply': '直接投递', 'inspect_jd': '查看详情'}
        decision = decision_map.get(result.get('decision'), str(result.get('decision') or ''))
        cache_tag = '（缓存）' if value.get('cache_hit') else ''
        return f"列表粗筛{_card_title(value.get('card'))} → {decision}{cache_tag}｜{result.get('reason', '')}"
    if kind == 'list_screen_error':
        return f"列表粗筛异常：{_card_title(value.get('card'))}｜{value.get('code', '')}: {value.get('message', '')}"
    if kind == 'direct_apply_before_delivery':
        screen = value.get('list_screen') or {}
        return f"列表直投准备：{_card_title(value.get('card'))}｜{screen.get('reason', '')}"
    if kind in ('collection', 'resume_recovery', 'resume_reader_rebind'):
        title = (value.get('title') or {}).get('value', '') if isinstance(value.get('title'), dict) else ''
        jd = str(value.get('jd') or '')
        status = value.get('status')
        reason = value.get('reason')
        elapsed = value.get('elapsed_s')
        elapsed_text = f"{elapsed:.2f}s" if isinstance(elapsed, (int, float)) else str(elapsed)
        header = (f"JD 采集：{title or _card_title(value.get('job_key'))}｜状态：{status}（{reason}）｜"
                  f"耗时 {elapsed_text}｜滑动 {value.get('scrolls', 0)} 次｜正文 {len(jd)} 字")
        if jd:
            return header + '\nJD 摘要：' + _shorten(jd, 240)
        return header
    if kind == 'analysis_input':
        job = value.get('job') or {}
        jd = str(job.get('jd') or '')
        return f"提交模型打分：{job.get('title') or job.get('id', '')}（JD {len(jd)} 字）"
    if kind == 'http' and value.get('path') == '/api/chat':
        elapsed = value.get('elapsed_s')
        elapsed_text = f"{elapsed:.2f}s" if isinstance(elapsed, (int, float)) else str(elapsed)
        reply = ''
        try:
            raw = base64.b64decode(value.get('raw_response_base64', ''), validate=True).decode('utf-8', errors='replace')
            parsed = json.loads(raw)
            content = ((parsed.get('message') or {}).get('content') or '').strip()
            if content:
                reply = '｜输出：' + _shorten(content.replace('\n', ' '), 180)
        except Exception:
            pass
        return f"模型调用 /api/chat｜HTTP {value.get('http_status')}｜耗时 {elapsed_text}{reply}"
    if kind in ('analysis_before_delivery', 'result', 'trial_result'):
        if 'reverse_excluded' in value:
            return f"初筛跳过：{_card_title(value.get('card'))}｜{value['reverse_excluded']}"
        if 'already_contacted' in value:
            return f"已沟通跳过：{_card_title(value.get('card'))}｜按钮为 {value['already_contacted']}"
        if 'error' in value:
            title = _card_title(value.get('card')) or (value.get('job') or {}).get('title', '')
            err = value['error']
            if isinstance(err, dict):
                err_text = f"{err.get('code', '')}: {err.get('message', '')}"
            else:
                reason = value.get('reason')
                err_text = f"{err}（{reason}）" if reason else str(err)
            return f"分析失败：{title}｜{err_text}"
        scoring = value.get('scoring') or {}
        if scoring:
            job = value.get('job') or {}
            title = job.get('title') or _card_title(value.get('card')) or job.get('id', '')
            score = scoring.get('score')
            threshold = scoring.get('pass_threshold')
            label = scoring.get('decision_label') or scoring.get('decision') or ''
            reason = scoring.get('reason') or '；'.join(scoring.get('reasons') or [])
            elapsed = value.get('analysis_elapsed_s')
            elapsed_text = f"｜耗时 {elapsed:.2f}s" if isinstance(elapsed, (int, float)) else ''
            prefix = '试跑结果' if kind == 'trial_result' else 'AI 评分结果'
            return f"{prefix}：{title} → {score} 分（阈值 {threshold}，{label}）{elapsed_text}\n理由：{reason}"
        return ''
    if kind == 'delivery_confirmation':
        confirmed = value.get('confirmed')
        status = '投递成功' if confirmed is True else '跳过（不可沟通）' if confirmed is False else '待确认'
        tag = '（列表直投）' if value.get('direct_apply') else ''
        return f"投递确认{tag}：{_card_title(value.get('card'))} → {status}"
    if kind in ('task_error', 'service_error', 'device_error', 'delivery_recovery', 'setup_error'):
        msg = value.get('message') or value.get('error') or _json(value)
        return f"[{kind}] {msg}"
    return ''
