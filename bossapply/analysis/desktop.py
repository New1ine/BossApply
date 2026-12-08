"""Serial desktop analysis, cancellable client waits and bounded semantic cache.

The HTTP helper has no device or controller reference. Only the owner worker can
accept its result, cache it, score it or advance traversal after a stop check.
"""
from collections import OrderedDict
import copy
from dataclasses import asdict
import hashlib
import json
import threading
import time
import uuid
from xml.etree import ElementTree

from . import ollama
from .contracts import (ANALYSIS_SCHEMA, LIST_SCREEN_SCHEMA, SCORE_SCHEMA, AnalysisError, AnalysisRequest, InputError,
                        saved_job, validate_analysis, validate_list_screen, validate_score_result)
from .evaluation import model_metadata
from .ollama import (OllamaAnalyzer, OllamaConfig, ConnectionError, RequestTimeout, ServiceError,
                     ResponseError, ModelUnavailable)
from .prompts import load_ai_prompts
from .scoring import evaluate_model_score, score_job
from .settings import normalize_analysis, resolved_rules
from ..engine.job_detail import JobDetailCollector
from ..engine.job_filters import list_skip_reason
from ..engine.workflow import Workflow
from ..diagnostics import Records
from ..job_rules import normalize_rule_settings

STOP_POLL_SECONDS = .05
SERVICE_FAILURE_LIMIT = 3
SERVICE_ERRORS = (ConnectionError, RequestTimeout, ServiceError, ResponseError)


def check_stop(stopped):
    if stopped.is_set():
        raise InterruptedError('已停止，旧分析结果作废')


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode('utf-8')).hexdigest()


def validate_desktop(config):
    settings = resolved_rules(config['ai'])
    options = normalize_analysis(config['analysis'])
    if not options['model']:
        raise ValueError('请填写目标服务中已安装的模型名称')
    if not settings.expectations.strip() and not settings.rules:
        raise ValueError('请填写岗位预期或匹配规则')
    load_ai_prompts()
    try:
        return settings, OllamaConfig(enabled=True, **{k: v for k, v in options.items() if k != 'check_limit'})
    except AnalysisError as exc:
        raise ValueError(str(exc)) from exc


class PendingRequest(RuntimeError):
    pass


class StopAwareAnalyzer(OllamaAnalyzer):
    def __init__(self, config, stopped, **kwargs):
        super().__init__(config, **kwargs)
        self.stopped = stopped

    def _json_request(self, *args, **kwargs):
        # A cancelled /tags request must not later start /chat in its helper.
        check_stop(self.stopped)
        return super()._json_request(*args, **kwargs)


class AnalysisRuntime:
    def __init__(self, capacity=128):
        self.cache = OrderedDict()
        self.capacity = capacity
        self.pending = None
        self.lock = threading.Lock()

    def call(self, function, stopped):
        check_stop(stopped)
        result, finished = {}, threading.Event()

        def work():
            try:
                result['value'] = function()
            except BaseException as exc:
                result['error'] = exc
            finally:
                finished.set()

        with self.lock:
            if self.pending is not None and self.pending.is_alive():
                raise PendingRequest('旧网络请求尚未退出，请稍后继续；客户端停止不代表服务器已停止推理')
            worker = threading.Thread(target=work, daemon=True, name='BossApply-model-request')
            self.pending = worker
            worker.start()
        while not finished.wait(STOP_POLL_SECONDS):
            check_stop(stopped)
        check_stop(stopped)
        # The Event is set just before Thread.run returns. Avoid a false busy
        # result when the next serial call starts during that tiny interval.
        worker.join(STOP_POLL_SECONDS)
        check_stop(stopped)
        if 'error' in result:
            raise result['error']
        return result['value']

    @staticmethod
    def key(request, config, metadata):
        return digest({'job': request.job, 'rules': request.rules,
                       'prompt': ollama.SYSTEM_PROMPT, 'prompt_version': ollama.PROMPT_VERSION,
                       'schema': ANALYSIS_SCHEMA, 'service': config.base_url,
                       'model': metadata['selected'], 'details': metadata['details'],
                       'service_version': metadata['check']['version'], 'parameters': asdict(config)})

    def analyze(self, analyzer, request, metadata, stopped, gate):
        key = self.key(request, analyzer.config, metadata)
        with gate:
            check_stop(stopped)
            cached = copy.deepcopy(self.cache.get(key))
            if cached is not None:
                self.cache.move_to_end(key)
        if cached is not None:
            result = validate_analysis(cached, request)
            check_stop(stopped)
            return result, True
        result = self.call(lambda: analyzer.analyze(request), stopped)
        result = validate_analysis(result, request)
        after = self.call(lambda: model_metadata(analyzer), stopped)
        if self.key(request, analyzer.config, after) != key:
            raise InputError('推理期间模型或服务标识变化，结果作废，不写入缓存')
        with gate:
            check_stop(stopped)
            self.cache[key] = copy.deepcopy(result)
            self.cache.move_to_end(key)
            while len(self.cache) > self.capacity:
                self.cache.popitem(last=False)
        return result, False

    @staticmethod
    def score_jd_key(expectations, rules, job, config, metadata, prompts):
        spec = prompts['jd_score']
        job_payload = {
            'title': str(job.get('title') or ''),
            'salary': str(job.get('salary') or ''),
            'requirements': [str(item) for item in (job.get('requirements') or [])][:30],
            'jd': str(job.get('jd') or ''),
        }
        return digest({'kind': 'jd_score', 'expectations': str(expectations or '').strip(),
                       'rules': rules or [], 'job': job_payload,
                       'prompt': spec['system_prompt'], 'prompt_version': spec['version'],
                       'schema': spec['output_schema'], 'service': config.base_url,
                       'model': metadata['selected'], 'details': metadata['details'],
                       'service_version': metadata['check']['version'], 'parameters': asdict(config)})

    def score_jd(self, analyzer, expectations, job, metadata, stopped, gate, *, rules=None):
        key = self.score_jd_key(expectations, rules, job, analyzer.config, metadata, analyzer.prompts)
        schema = analyzer.prompts['jd_score']['output_schema']
        with gate:
            check_stop(stopped)
            cached = copy.deepcopy(self.cache.get(key))
            if cached is not None:
                self.cache.move_to_end(key)
        if cached is not None:
            result = validate_score_result(cached, schema=schema)
            check_stop(stopped)
            return result, True
        result = self.call(lambda: analyzer.score_jd(expectations, job, rules=rules), stopped)
        result = validate_score_result(result, schema=schema)
        with gate:
            check_stop(stopped)
            self.cache[key] = copy.deepcopy(result)
            self.cache.move_to_end(key)
            while len(self.cache) > self.capacity:
                self.cache.popitem(last=False)
        return result, False

    @staticmethod
    def list_screen_key(rules, card, config, metadata, *, expectations='', prompts=None):
        spec = (prompts or load_ai_prompts())['list_screen']
        summary = {
            'title': str(card.get('title') or ''),
            'salary': str(card.get('salary') or ''),
            'requirements': [str(item) for item in (card.get('requirements') or [])][:20],
        }
        return digest({'kind': 'list_screen', 'card': summary,
                       'expectations': str(expectations or '').strip(), 'rules': rules or [],
                       'prompt': spec['system_prompt'], 'prompt_version': spec['version'],
                       'schema': spec['output_schema'], 'service': config.base_url,
                       'model': metadata['selected'], 'details': metadata['details'],
                       'service_version': metadata['check']['version'], 'parameters': asdict(config)})

    def screen_list_card(self, analyzer, rules, card, metadata, stopped, gate, *, expectations=''):
        key = self.list_screen_key(rules, card, analyzer.config, metadata,
                                   expectations=expectations, prompts=analyzer.prompts)
        schema = analyzer.prompts['list_screen']['output_schema']
        with gate:
            check_stop(stopped)
            cached = copy.deepcopy(self.cache.get(key))
            if cached is not None:
                self.cache.move_to_end(key)
        if cached is not None:
            result = validate_list_screen(cached, schema=schema)
            check_stop(stopped)
            return result, True
        result = self.call(lambda: analyzer.screen_list_card(rules, card, expectations=expectations), stopped)
        result = validate_list_screen(result, schema=schema)
        with gate:
            check_stop(stopped)
            self.cache[key] = copy.deepcopy(result)
            self.cache.move_to_end(key)
            while len(self.cache) > self.capacity:
                self.cache.popitem(last=False)
        return result, False


class RecordedWorkflow(Workflow):
    def __init__(self, *args, record=lambda kind, value: None, **kwargs):
        super().__init__(*args, **kwargs)
        self.record = record

    def _adb_call(self, operation, *args, **kwargs):
        try:
            result = super()._adb_call(operation, *args, **kwargs)
        except Exception as exc:
            self.record('device_error', {'operation': operation, 'error': str(exc)})
            raise
        if operation == 'dump_ui':
            self.record('ui_snapshot', {'step': kwargs.get('ui_step'),
                                        'xml': ElementTree.tostring(result, encoding='unicode') if result is not None else None})
        return result


class ReadOnlyWorkflow(RecordedWorkflow):
    def ui_samples(self, *args, **kwargs):
        kwargs['dismiss_reminders'] = False
        return super().ui_samples(*args, **kwargs)

    def _forbidden(self, *args, **kwargs):
        raise RuntimeError('只分析模式禁止招呼、发送和投递计数')

    apply_one = apply_open_detail = _greet = complete_delivery = greeting_button = send_image = select_image = click = record_card = run = _run_delivery = _forbidden


class AnalysisRunner:
    workflow_class = ReadOnlyWorkflow
    task_label = '只分析'
    start_message = '只分析已开始；不会招呼或发送，详细记录已保存'

    def __init__(self, adb, config, checkpoint, state, runtime, stopped, gate, records,
                 notify=lambda state: None, log=lambda message: None):
        config = copy.deepcopy(config)
        config['ai'] = normalize_rule_settings(config['ai'])
        self.config, self.checkpoint, self.state = config, checkpoint, state
        self.runtime, self.stopped, self.gate = runtime, stopped, gate
        self.records, self.notify, self.log = records, notify, log
        self.workflow = self.workflow_class(adb, config, checkpoint=checkpoint,
                                         log=lambda message: records.write('workflow', message), record=records.write)
        self.collector = JobDetailCollector(self.workflow)
        for name in ('checked', 'pass', 'skip', 'review', 'failure'):
            state.setdefault(name, 0)

    def _has_budget(self):
        return self.state['checked'] < self.config['analysis']['check_limit']

    def _resume_pending(self, pending):
        return False

    def _read_usable(self, read):
        return read.status == 'complete' and read.return_status == 'complete'

    def _can_direct_apply(self):
        return False

    def _skip_contacted_jobs(self):
        return False

    def _direct_apply(self, card, screen_result):
        raise RuntimeError('当前模式不允许列表直接投递')

    def _finish(self, card, outcome, record):
        with self.gate:
            check_stop(self.stopped)
            self.state[outcome] += 1
            self.checkpoint.anchor = card['key']
            self.checkpoint.processed.add(card['key'])
            self.state.pop('pending', None)
            self.notify(self.state)
        self.records.write('result', record)

    def _collect(self, card, resume):
        open_detail = True
        if resume:
            # Inspect first; never blindly Back or tap a card coordinate on a detail page.
            for root in self.workflow.ui_samples(time.monotonic() + self.workflow.timeout):
                if self.workflow.job_list_cards(root) is not None:
                    break
                if self.workflow.detail_buttons(root):
                    open_detail = False
                    break
            else:
                raise RuntimeError('无法确认恢复页面，请返回职位列表后继续')
        if not open_detail:
            # Use identity-checked collector recovery, then reread from the top.
            partial = self.collector.collect(card, open_detail=False, return_to_list=True)
            self.records.write('resume_recovery', partial.to_dict())
            check_stop(self.stopped)
            if partial.return_status != 'complete':
                return partial
        return self.collector.collect(card, open_detail=True, return_to_list=True)

    def run(self):
        settings, model_config = validate_desktop(self.config)
        prompts = load_ai_prompts()
        session_id = uuid.uuid4().hex
        records, stopped = self.records, self.stopped
        analyzer = StopAwareAnalyzer(model_config, stopped, prompts=prompts, trace=lambda event: records.write(
            'http', {**event, 'session_id': session_id, 'discarded_after_stop': stopped.is_set()}))
        self.records.write('session', {
            'config': self.config,
            'prompt_source': prompts['source_path'],
            'jd_score_version': prompts['jd_score']['version'],
            'list_screen_version': prompts['list_screen']['version'],
        })
        local_started = False
        for attempt in range(SERVICE_FAILURE_LIMIT):
            try:
                metadata = self.runtime.call(lambda: model_metadata(analyzer), self.stopped)
                break
            except ConnectionError as exc:
                self.records.write('service_error', {'attempt': attempt + 1, 'error': str(exc)})
                if not local_started:
                    local_started = True
                    try:
                        from ..setup.service import start_existing_local_service
                        self.runtime.call(lambda: start_existing_local_service(self.config), self.stopped)
                        self.log('已自动启动本机模型服务')
                        continue
                    except (ValueError, AnalysisError, OSError):
                        pass
                if attempt + 1 == SERVICE_FAILURE_LIMIT:
                    raise RuntimeError(f'模型服务持续不可用，已结束{self.task_label}任务') from exc
                if self.stopped.wait(.2):
                    raise InterruptedError
            except SERVICE_ERRORS as exc:
                self.records.write('service_error', {'attempt': attempt + 1, 'error': str(exc)})
                if attempt + 1 == SERVICE_FAILURE_LIMIT:
                    raise RuntimeError(f'模型服务持续不可用，已结束{self.task_label}任务') from exc
                if self.stopped.wait(.2):
                    raise InterruptedError
        self.records.write('model', metadata)
        threshold = settings.scoring.pass_threshold
        self.log(f'{self.task_label}已开始（模型：{model_config.model}，通过分：{threshold:g}）')
        failures = 0
        cards = None
        started = time.monotonic()
        expectations = settings.expectations
        explicit_rules = settings.analysis_rules() if settings.rules else None
        try:
            while self.state.get('pending') or self._has_budget():
                check_stop(self.stopped)
                pending = self.state.get('pending')
                resumed = pending is not None
                if resumed and self._resume_pending(pending):
                    cards = None
                    continue
                if pending is None:
                    card, cards = self.workflow.next_card(cards)
                    if card is None:
                        self.log(f'列表已结束，{self.task_label}任务完成')
                        break
                    with self.gate:
                        check_stop(self.stopped)
                        pending = {'card': card}
                        self.state['pending'] = pending
                        self.state['checked'] += 1
                        self.notify(self.state)
                    self.log(f"[{self.state['checked']}] 检查：{card['title']}")
                card = pending['card']
                reason = list_skip_reason(self.config['filters'], card, ai_enabled=True)
                if reason:
                    self.log(f"  → 跳过（{reason}）")
                    self._finish(card, 'skip', {'card': card['key'], 'reverse_excluded': reason})
                    continue
                if self._skip_contacted_jobs() and (contact_status := card.get('contact_status')):
                    self.log(f"  → 跳过（列表显示「{contact_status}」，已沟通过）")
                    self._finish(card, 'skip', {'card': card['key'], 'already_contacted': contact_status})
                    continue
                if (self.config['ai'].get('list_screening') and 'job' not in pending
                        and 'list_screen' not in pending):
                    try:
                        screen_result, screen_hit = self.runtime.screen_list_card(
                            analyzer, explicit_rules, card, metadata, self.stopped, self.gate,
                            expectations=expectations)
                        check_stop(self.stopped)
                        pending['list_screen'] = screen_result
                        self.records.write('list_screen', {'card': card['key'], 'result': screen_result,
                                                           'cache_hit': screen_hit})
                        decision = screen_result['decision']
                        if decision == 'skip':
                            self.log(f"  → 列表粗筛跳过：{screen_result['reason']}")
                            self._finish(card, 'skip', {'card': card['key'], 'list_screen': screen_result})
                            failures = 0
                            continue
                        if (decision == 'direct_apply'
                                and self.config['ai'].get('fast_apply_on_clear_match')
                                and self._can_direct_apply()):
                            self.log(f"  → 列表粗筛直投：{screen_result['reason']}")
                            self._direct_apply(card, screen_result)
                            cards = None
                            failures = 0
                            continue
                        self.log(f"  → 列表粗筛：查看详情（{screen_result['reason']}）")
                    except AnalysisError as exc:
                        self.records.write('list_screen_error', {'card': card['key'], 'code': exc.code,
                                                                 'message': str(exc)})
                        if isinstance(exc, ModelUnavailable):
                            raise RuntimeError(f'所选模型不可用，已结束{self.task_label}任务') from exc
                        self.log(f"  → 列表粗筛异常（{exc}），转为读取详情")
                if 'job' not in pending:
                    read = self._collect(card, resumed)
                    self.records.write('collection', read.to_dict())
                    check_stop(self.stopped)
                    cards = None
                    if not self._read_usable(read):
                        returned = read.return_status == 'complete'
                        if not returned:
                            try:
                                cards = self.workflow.wait_job_list()
                                returned = True
                            except InterruptedError:
                                raise
                            except (OSError, RuntimeError):
                                pass
                        if read.reason in ('already_contacted', 'greeting_unavailable'):
                            label = read.contact_status or (
                                '继续沟通' if read.reason == 'already_contacted' else '非立即沟通'
                            )
                            self.log(f"  → 跳过（按钮为「{label}」，非立即沟通）")
                            self._finish(card, 'skip', {'card': card['key'], 'already_contacted': label,
                                                        'reason': read.reason, 'return_status': read.return_status})
                            if not returned:
                                raise RuntimeError(f'跳过已沟通职位（{label}）后未确认返回列表，已暂停')
                            continue
                        self.log(f"  → 读取详情失败（{read.reason}），已跳过")
                        self._finish(card, 'failure', {'card': card['key'], 'error': 'jd_read_failed',
                                                        'reason': read.reason, 'return_status': read.return_status})
                        if not returned:
                            raise RuntimeError(f'读取详情失败（{read.reason}）且未确认返回列表，已暂停')
                        continue
                    job = saved_job(read.to_dict())
                    # Collector IDs change per read; content defines analysis identity.
                    job['id'] = 'jd-' + digest({k: v for k, v in job.items() if k != 'id'})[:24]
                    pending['job'] = job
                job = pending['job']
                try:
                    self.records.write('analysis_input', {'expectations': expectations, 'job': job,
                                                          'parameters': self.config['analysis']})
                    analysis_start = time.monotonic()
                    score_result, hit = self.runtime.score_jd(
                        analyzer, expectations, job, metadata, self.stopped, self.gate, rules=explicit_rules)
                    check_stop(self.stopped)
                    elapsed = time.monotonic() - analysis_start
                    scoring = evaluate_model_score(score_result, threshold)
                    verdict = '通过' if scoring['decision'] == 'pass' else '跳过'
                    self.log(f"  → AI 评分：{scoring['score']:g} 分（{verdict}，{elapsed:.1f}s）— {scoring['reason']}")
                    self._finish(card, scoring['decision'], {'job': job, 'analysis': score_result, 'scoring': scoring,
                                 'cache_hit': hit, 'analysis_elapsed_s': elapsed})
                    failures = 0
                except AnalysisError as exc:
                    self.log(f"  → AI 分析失败：{exc}")
                    self._finish(card, 'failure', {'job': job, 'error': {'code': exc.code, 'message': str(exc)}})
                    if isinstance(exc, ModelUnavailable):
                        raise RuntimeError(f'所选模型不可用，已结束{self.task_label}任务') from exc
                    failures = failures + 1 if isinstance(exc, SERVICE_ERRORS) else 0
                    if failures >= SERVICE_FAILURE_LIMIT:
                        raise RuntimeError(f'模型服务连续三次失败，已结束{self.task_label}任务') from exc
            self.log(f'{self.task_label}任务完成')
        finally:
            self.workflow._report_timings(time.monotonic() - started)
