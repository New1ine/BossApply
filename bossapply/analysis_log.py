"""Readable diagnostics derived from recorded events, never model input or policy."""
import base64
import hashlib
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


def _job(job):
    jd = job.get('jd', '')
    if not isinstance(jd, str):
        jd = ''
    lines = [f"岗位：{job.get('title', '')} / {job.get('company', '')} / ID {job.get('id', '')}",
             f"所记录 JD 原文：{len(jd)} 字符；SHA256 {hashlib.sha256(jd.encode('utf-8')).hexdigest()}",
             '以下分段仅帮助阅读日志，按原文标题划分；不拆分请求、不截断 JD、不自动生成用户规则。']
    for index, section in enumerate(jd_sections(jd), 1):
        lines += [f"[分段 {index}：{section['heading']}；原文字符 {section['start']}:{section['end']}；起始行 {section['line_start']}]",
                  section['text']]
    return '\n'.join(lines)


def readable_event(kind, value):
    """Return a projection; analysis.jsonl always retains the original event."""
    if kind == 'workflow' and isinstance(value, str):
        return '原自动化/阶段计时记录\n' + value
    if not isinstance(value, dict):
        return ''
    if kind == 'task':
        return '任务启动/恢复\n' + _json(value)
    if kind == 'session':
        config = value.get('config', {})
        ai = config.get('ai', {})
        return ('筛选规范\n输入只有岗位规则和完整 JD；模型返回状态及 JD 原文依据，程序评分。\n'
                '日志用于人工排查/调整提示或规则，不会自动训练模型；规则或模型变化后重新验证阈值。\n'
                f"提示版本：{value.get('prompt_version')}\n"
                '岗位预期：' + ai.get('expectations', '') + '\n'
                '显式规则：' + _json(ai.get('rules', [])) + '\n'
                '程序评分设置：' + _json(ai.get('scoring', {})) + '\n'
                '实际系统提示：\n' + value.get('prompt', '') + '\n'
                '模型输出 Schema：\n' + _json(value.get('schema')))
    if kind in ('collection', 'resume_recovery', 'resume_reader_rebind'):
        frames = []
        for index, snapshot in enumerate(value.get('snapshots', []), 1):
            frames += [f"[实际采集帧 {index}]",
                       _json({key: item for key, item in snapshot.items() if key != 'blocks'}),
                       '当前控件读出的正文块（可能与相邻帧重叠；不是独立模型请求）：',
                       _json(snapshot.get('blocks', []))]
        return (f"JD 采集：{value.get('status')}；原因 {value.get('reason')}；"
                f"耗时 {value.get('elapsed_s')} 秒；展开 {len(value.get('expansions', []))} 次；"
                f"滑动 {value.get('scrolls')} 次；返回 {value.get('return_status')}\n"
                + '\n'.join(frames) + '\n最终采集正文（失败时仅为已采集片段，不会冒充完整 JD）：\n'
                + _job({'jd': value.get('jd', ''), 'id': value.get('collection_id', ''),
                        **{k: value.get(k, {}).get('value', '') for k in ('title', 'company')}}))
    if kind == 'analysis_input':
        return ('准备匹配（缓存命中时也保留实际输入）\n' + _job(value['job']) + '\n'
                '用户规则：\n' + _json(value['rules']) + '\n'
                '推理参数：\n' + _json(value['parameters']))
    if kind in ('model', 'model_at_analysis'):
        return '目标服务模型摘要及量化（用于缓存失效核对）\n' + _json(value)
    if kind == 'http' and value.get('path') == '/api/chat':
        raw = base64.b64decode(value.get('raw_response_base64', ''), validate=True).decode('utf-8', errors='replace')
        return (f"模型 HTTP 请求/原始响应；耗时 {value.get('elapsed_s')} 秒；HTTP {value.get('http_status')}；"
                f"响应完整 {value.get('response_complete')}；停止后废弃 {value.get('discarded_after_stop', False)}\n"
                '停止后废弃的响应不能评分或触发动作；客户端退出不等于服务端推理终止。\n'
                '实际请求（含模型、预算、系统提示、完整岗位输入及输出 Schema）：\n'
                + _json(value.get('request')) + '\n原始响应（未修复、未补写）：\n' + raw)
    if kind in ('analysis_before_delivery', 'result', 'trial_result'):
        lines = [('投递交接前分析记录（此时尚不代表发送成功）' if kind == 'analysis_before_delivery' else '分析结果')]
        if 'job' in value:
            lines.append('岗位 ID：' + value['job'].get('id', ''))
        if 'analysis' in value:
            lines += ['模型结构化返回（经 Schema 和原文引用校验）：', _json(value['analysis'])]
        if 'scoring' in value:
            lines += ['程序评分：100 × Σ(软规则权重 × 状态系数) / 全部软规则权重；未知不缩小分母。',
                      '符合=1、部分符合=所配置系数（默认0.5）、不符/未知=0；用户硬冲突否决，核心未知不放行。',
                      _json(value['scoring'])]
        if 'error' in value:
            lines += ['读取/模型/校验失败：', _json(value['error'])]
        lines += ['阶段记录：', _json({k: v for k, v in value.items() if k not in ('job', 'analysis', 'scoring')})]
        return '\n'.join(lines)
    if kind == 'delivery_confirmation':
        return ('原自动化实际成功确认（AI 通过不计成功）\n' + _json(value))
    if kind in ('task_error', 'service_error', 'device_error', 'delivery_recovery', 'setup_error'):
        return kind + '\n' + _json(value)
    return ''
