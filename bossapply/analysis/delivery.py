"""Program-gated handoff to existing delivery actions; no model device access."""
from contextlib import contextmanager
import time

from .desktop import AnalysisRunner, RecordedWorkflow, check_stop, digest
from .contracts import saved_job
from ..engine.job_detail import parse_detail, title_matches
from ..engine.uixml import query
from ..engine.workflow import CHAT_INPUT, MEDIA_IDS


class PageChanged(RuntimeError):
    pass


class AiDeliveryRunner(AnalysisRunner):
    workflow_class = RecordedWorkflow
    task_label = 'AI 投递'
    start_message = 'AI 筛选投递已开始；只有程序放行后才执行原投递动作'

    def __init__(self, *args, progress=lambda n, title: None, **kwargs):
        super().__init__(*args, **kwargs)
        if not (self.config['ai']['enabled'] and self.config['ai']['auto_apply']):
            raise ValueError('AI 自动投递未开启')
        self.workflow.progress = progress
        self.collector.skip_contacted = True

    def _has_budget(self):
        return self.checkpoint.used < self.config['run']['limit']

    def _read_usable(self, read):
        return read.status == 'complete' and read.return_status == 'not_requested'

    def _can_direct_apply(self):
        return True

    def _skip_contacted_jobs(self):
        return True

    def _direct_apply(self, card, screen_result):
        pending = self.state['pending']
        with self.gate:
            check_stop(self.stopped)
            previous = pending.get('analysis_outcome')
            if previous != 'pass':
                if previous is not None:
                    self.state[previous] -= 1
                self.state['pass'] += 1
                pending['analysis_outcome'] = 'pass'
            self.notify(self.state)
        record = {'card': card['key'], 'list_screen': screen_result, 'direct_apply': True}
        self.records.write('direct_apply_before_delivery', record)
        check_stop(self.stopped)
        if self._has_budget():
            with self._dispatch_guard():
                pass
            result = self.workflow.apply_one(card)
            pending['delivery_finished'] = True
            self.workflow.complete_delivery(card, result)
            self.records.write('delivery_confirmation', {'card': card['key'], 'confirmed': result,
                                                         'direct_apply': True})
            self._log_delivery_outcome(card, result)
        else:
            self.workflow.record_card(card, False)
            pending['delivery_finished'] = True
        with self.gate:
            check_stop(self.stopped)
            self.state.pop('pending', None)
        self.records.write('result', record)

    def _verify(self, root, pending):
        check_stop(self.stopped)
        read = pending.get('read')
        if (read is None or not read.snapshots or self.workflow.job_list_cards(root) is not None
                or query(root, id=CHAT_INPUT) is not None or not self.workflow.detail_buttons(root)):
            raise PageChanged('当前页面不是已采集的职位详情，未发送')
        snapshot = parse_detail(root)
        if (snapshot.loading or snapshot.blocked
                or not self.collector._bound_to_job(snapshot, tuple(pending['card']['key']), read)
                or snapshot.window_id != read.snapshots[-1]['window_id']
                or not snapshot.blocks or any(block not in read.jd for block in snapshot.blocks)
                or snapshot.salary and read.salary.value and snapshot.salary != read.salary.value):
            raise PageChanged('职位身份或详情页面已变化，未发送')

    def _current_root(self):
        for root in self.workflow.ui_samples(time.monotonic() + self.workflow.timeout,
                                             step='job_detail', dismiss_reminders=False):
            check_stop(self.stopped)
            return root
        raise PageChanged('无法读取当前页面，未发送')

    def _resume_pending(self, pending):
        # No old callback is retained. Every new worker inspects the actual UI.
        root = self._current_root()
        if pending.get('delivery_started') or pending.get('delivery_finished'):
            if pending['card']['key'] not in self.checkpoint.processed:
                # Conservatively reserve the original quota if dispatch began
                # but the old worker could not establish its outcome.
                self.workflow.record_card(pending['card'], None)
            if self.workflow.job_list_cards(root) is None:
                if self.workflow.detail_buttons(root):
                    self._verify(root, pending)
                elif (query(root, id=CHAT_INPUT) is None
                      and not any(query(root, id=item) is not None for item in MEDIA_IDS)):
                    raise PageChanged('恢复时页面无法识别，未执行发送；请返回列表后继续')
                # Recovery has no greeting/image action, even on a chat/picker.
                self.workflow.recover_to_list(pending['card'])
            with self.gate:
                check_stop(self.stopped)
                self.state.pop('pending', None)
            self.records.write('delivery_recovery', {'card': pending['card']['key'], 'resent': False})
            return True
        if 'job' in pending:
            if self.workflow.job_list_cards(root) is not None:
                # A manual return to list invalidates the old page binding.
                pending.pop('job', None)
                pending.pop('read', None)
            else:
                read = pending.get('read')
                if read and read.snapshots and root.get('window-id') != read.snapshots[-1]['window_id']:
                    # A new UiAutomation connection can assign a new window
                    # ID to the same activity. Establish a new full binding;
                    # never carry the old control/window evidence forward.
                    snapshot = parse_detail(root)
                    if (snapshot.identity_ambiguous or not title_matches(snapshot.title, pending['card']['key'][0])
                            or not self.workflow.detail_buttons(root) or query(root, id=CHAT_INPUT) is not None):
                        raise PageChanged('恢复后的窗口身份无法独立确认，未发送')
                    rebound = self.collector.collect(pending['card'], open_detail=False, return_to_list=False)
                    self.records.write('resume_reader_rebind', rebound.to_dict())
                    check_stop(self.stopped)
                    if not self._read_usable(rebound):
                        raise PageChanged('恢复后未能重新完整采集当前详情，未发送')
                    job = saved_job(rebound.to_dict())
                    job['id'] = 'jd-' + digest({k: v for k, v in job.items() if k != 'id'})[:24]
                    pending.update(read=rebound, job=job)
                    root = self._current_root()
                self._verify(root, pending)
        return False

    def _collect(self, card, resume):
        if resume:
            root = self._current_root()
            if self.workflow.job_list_cards(root) is None:
                if not self.workflow.detail_buttons(root):
                    raise PageChanged('恢复时无法确认职位列表或详情，未发送')
                # Partial collection may be scrolled: identity-checked return
                # and reread from the top, only in this interrupted case.
                partial = self.collector.collect(card, open_detail=False, return_to_list=True)
                self.records.write('resume_recovery', partial.to_dict())
                check_stop(self.stopped)
                if partial.return_status != 'complete' or partial.reason in ('already_contacted', 'greeting_unavailable'):
                    return partial
        read = self.collector.collect(card, return_to_list=False)
        self.state['pending']['read'] = read
        check_stop(self.stopped)
        if read.status != 'complete':
            if read.snapshots:
                self.collector._return_to_list(tuple(card['key']), read)
                check_stop(self.stopped)
            if read.return_status != 'complete':
                try:
                    self.workflow.recover_to_list(card)
                except InterruptedError:
                    raise
                except (OSError, RuntimeError):
                    pass
                else:
                    read.return_status = 'complete'
        return read

    def _log_delivery_outcome(self, card, result):
        limit = int(self.config['run'].get('limit', 0))
        if result is True:
            self.log(f"  → 投递成功（{self.checkpoint.success}/{limit}）")
        elif result is False:
            label = getattr(self.workflow, '_last_skip_button', '')
            detail = f"按钮为「{label}」，非立即沟通" if label else "该职位不可立即沟通或已沟通过"
            self.log(f"  → 跳过投递（{detail}）")
        else:
            self.log("  → 招呼结果待确认（超时未确认进入聊天页）")

    @contextmanager
    def _dispatch_guard(self):
        # Same lock as Controller.halt: cancellation and dispatch have a single
        # ordering point. A command already dispatched cannot be retracted.
        with self.gate:
            check_stop(self.stopped)
            if not self._has_budget():
                raise RuntimeError('投递名额已用完，未发送')
            self.state['pending']['delivery_started'] = True
            yield

    def _finish(self, card, outcome, record):
        pending = self.state['pending']
        with self.gate:
            check_stop(self.stopped)
            # Analysis results and confirmed delivery are separate counters.
            # Resuming this same card may re-score it but must not double count.
            previous = pending.get('analysis_outcome')
            if previous != outcome:
                if previous is not None:
                    self.state[previous] -= 1
                self.state[outcome] += 1
                pending['analysis_outcome'] = outcome
            self.notify(self.state)
        scoring = record.get('scoring', {})
        eligible = (outcome == 'pass' and scoring.get('decision') == 'pass'
                    and scoring.get('threshold_met') is True
                    and not scoring.get('vetoes') and not scoring.get('pending_rules'))
        # Preserve the analysis even if stop/page validation prevents handoff.
        self.records.write('analysis_before_delivery', record)
        check_stop(self.stopped)
        if eligible and self._has_budget():
            result = self.workflow.apply_open_detail(
                card, verify=lambda root: self._verify(root, pending), guard=self._dispatch_guard)
            pending['delivery_finished'] = True
            self.workflow.complete_delivery(card, result)
            self.records.write('delivery_confirmation', {'card': card['key'], 'confirmed': result})
            self._log_delivery_outcome(card, result)
        else:
            read = pending.get('read')
            if read is not None and read.return_status == 'not_requested':
                if read.snapshots:
                    self.collector._return_to_list(tuple(card['key']), read)
                    check_stop(self.stopped)
                if read.return_status != 'complete':
                    try:
                        self.workflow.recover_to_list(card)
                    except InterruptedError:
                        raise
                    except (OSError, RuntimeError) as exc:
                        raise PageChanged(f'未确认安全返回列表，未发送：{exc}') from exc
                    read.return_status = 'complete'
            self.workflow.record_card(card, False)
            pending['delivery_finished'] = True
        with self.gate:
            check_stop(self.stopped)
            self.state.pop('pending', None)
        self.records.write('result', record)
