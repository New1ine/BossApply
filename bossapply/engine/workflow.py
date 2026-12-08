"""按顺序投递：已实测的 BOSS UI 动作在此逐个封装。"""
import re
import time
import unicodedata
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field

from .adb_client import AdbTimeoutError, ComponentUiTransition, TransientUiDumpError, UiDumpError
from .uixml import query, queries, rect, middle, list_cards
from .scrolling import find_anchor, observed_list_motion, plan_job_swipe
from .list_state import job_list_state
from .job_filters import KEYWORD_SCOPES, matching_keyword, keyword_skip_reason, salary_result, effective_filters, list_skip_reason


BOSS_PACKAGE = "com.hpbr.bosszhipin"
DETAIL_BUTTONS = ("btn_chat", "btn_youxuan", "btn_continue_chat")
GREETING_LABEL = "立即沟通"
CONTACTED_LABELS = ("继续沟通", "已沟通")
CHAT_INPUT = "editText_with_scrollbar"
IMAGE_WAIT_LOG_INTERVAL = 5
MAX_RECOVERY_BACKS = 6
MAX_ALBUM_SCROLLS = 12
COMPONENT_POLL_INTERVAL = 0.04
COMPONENT_SAME_PAGE_GUARD = 0.12
COMPONENT_STABLE_WINDOW = 0.14
COMPONENT_STEP_TIMEOUT = 6.0
COMPONENT_UNCHANGED_WINDOW = 0.24
COMPONENT_TRANSITION_LABELS = {"moving": "界面移动中", "changed": "读取期间界面变化"}
TIMING_STEPS = {
    "job_list": "职位列表",
    "job_scroll": "职位列表短滑",
    "job_detail": "打开职位详情",
    "chat": "进入聊天",
    "attachment_menu": "打开附件菜单",
    "image_menu": "打开图片菜单",
    "media_menu": "打开相册图片",
    "album_list": "打开并查找相册",
    "album_scroll": "滑动查找相册",
    "image_grid": "打开指定相册",
    "image_selection": "勾选图片",
    "image_original": "选择原图",
    "image_top": "顶部确认",
    "image_preview": "预览确认并发送",
    "image_sent": "确认返回聊天",
    "return_list": "返回职位列表",
    "quota_reminder": "处理沟通次数提示",
}
TIMING_DEFAULTS = {
    "poll_interval": 0.1,
    "ui_dump_timeout": 10.0,
    "ui_dump_retry_delay": 0.25,
    "job_swipe_duration": 200,
    "album_swipe_duration": 300,
}
ALBUM_IDS = ("album_name", "tv_album_name")
MEDIA_IDS = (*ALBUM_IDS, "mGalleryTextView", "media_thumbnail", "button_preview", "button_apply")
ALBUM_COUNT_SUFFIX = re.compile(
    r'(?:\s*\(\s*[0-9]+(?:,[0-9]{3})*\s*(?:张|项|个)?\s*\)|\s+[0-9]+(?:,[0-9]{3})*\s*(?:张|项|个))\s*$'
)
PREVIEW_CONFIRM_LABEL = re.compile(
    r"(?:确定|确认|发送|确认发送|确定发送)"
    r"(?:\s*\(\s*(?P<count>[1-9][0-9]*)(?:\s*/\s*[0-9]+|\s*张)?\s*\))?"
)
CONTACT_QUOTA_REMINDER = re.compile(
    r"您今天已与[0-9]{1,3}位BOSS沟通[，,]还剩(?P<remaining>[0-9]{1,3})次沟通机会哦"
)
ADB_TIMING_LABELS = {
    "dump_ui": "读取控件 XML",
    "tap": "点击（含操作停顿）",
    "swipe_short": "滑动（含操作停顿）",
    "swipe": "按列表坐标滑动",
    "back": "返回键（含操作停顿）",
    "wait": "轮询和重试间隔",
}


class UiTimeoutError(RuntimeError):
    """等待目标页面或控件超时。"""


@dataclass
class _Duration:
    count: int = 0
    total: float = 0.0
    longest: float = 0.0

    def add(self, seconds):
        self.count += 1
        self.total += seconds
        self.longest = max(self.longest, seconds)

    def describe(self):
        return (f"{self.count} 次，合计 {self.total:.3f} 秒，"
                f"平均 {self.total / self.count:.3f} 秒，最慢 {self.longest:.3f} 秒")


@dataclass
class DeliveryCheckpoint:
    processed: set[tuple[str, str]] = field(default_factory=set)
    anchor: tuple[str, str] | None = None
    success: int = 0
    skipped: int = 0
    unconfirmed: int = 0
    scroll_scale: float = 1.0

    @property
    def used(self):
        return self.success + self.unconfirmed


def _image_indices(config):
    image = config.get("image", {})
    if "indices" in image:
        indices = image["indices"]
    else:
        try:
            indices = [int(image.get("index", 1))]
        except (TypeError, ValueError, OverflowError):
            raise ValueError("图片序号必须是大于 0 的整数") from None
    if not isinstance(indices, list):
        raise ValueError("图片序号必须是列表")
    if any(type(index) is not int or index < 1 for index in indices):
        raise ValueError("图片序号必须是大于 0 的整数")
    return list(dict.fromkeys(indices or [1]))


def _confirmation_label_matches(button):
    for child in button.iter("node"):
        for attribute in ("text", "content-desc"):
            label = unicodedata.normalize("NFKC", child.get(attribute, "")).strip()
            if match := PREVIEW_CONFIRM_LABEL.fullmatch(label):
                yield match


def button_labels(node):
    labels = []
    for child in node.iter("node"):
        for attribute in ("text", "content-desc"):
            label = unicodedata.normalize("NFKC", child.get(attribute, "")).strip()
            if label and label not in labels:
                labels.append(label)
    return labels


def _is_contacted_label(label):
    return label in CONTACTED_LABELS or label.startswith(CONTACTED_LABELS)


class _StableTarget:
    """Require a matching target in successive current component snapshots."""

    def __init__(self, *, min_stable_s=0.0):
        self.signature = None
        self.stable_since = None
        self.min_stable_s = min_stable_s

    def matches(self, node, root):
        if node is None or node.get("enabled") == "false" or rect(node) is None:
            self.signature = None
            self.stable_since = None
            return False
        labels = tuple((child.get("text", ""), child.get("content-desc", ""))
                       for child in node.iter("node") if child.get("text") or child.get("content-desc"))
        signature = (root.get("window-id"), node.get("resource-id"), node.get("enabled"), rect(node), labels)
        now = time.monotonic()
        if signature != self.signature:
            self.signature = signature
            self.stable_since = now
            return False
        if self.min_stable_s > 0 and now - self.stable_since < self.min_stable_s:
            return False
        return True


class Workflow:
    def __init__(self, client, config, log=lambda s: None, progress=lambda n, s: None, *,
                 checkpoint=None, resuming=False):
        self.adb = client
        self.cfg = config
        self.log = log
        self.progress = progress
        self.checkpoint = DeliveryCheckpoint() if checkpoint is None else checkpoint
        self.resuming = resuming
        self._component_mode = self.cfg.get("device", {}).get("ui_reader") == "component"
        raw_timeout = float(self.cfg["run"].get("timeout", 18))
        self.timeout = min(raw_timeout, COMPONENT_STEP_TIMEOUT) if self._component_mode else raw_timeout
        self.timing = {**TIMING_DEFAULTS, **self.cfg.get("timing", {})}
        self.ui_dump_retry_delays = tuple(self.timing["ui_dump_retry_delay"] * multiplier
                                          for multiplier in (1, 2, 4))
        self._quota_reminder_tapped = False
        self._quota_target = _StableTarget() if self._component_mode else None
        self._attachment_point = None
        self._verified_detail_skip = False
        self._last_skip_button = ""
        self._phase_times = {}
        self._adb_times = {}
        self._ui_times = {}
        self._component_transitions = {}
        self._job_viewport = None
        self._job_touch_slop = None
        self._job_list_end = False
        self._job_advance_scale = self.checkpoint.scroll_scale
        self._last_root = None
        self._last_dump_error = None

    def _describe_screen(self, root):
        if root is None:
            if self._last_dump_error:
                return f"未能获取手机界面（最近错误：{self._last_dump_error}）"
            return "未能获取手机界面（ADB 或手机组件无响应）"
        cards = self.job_list_cards(root)
        if cards is not None:
            state = job_list_state(root)
            extra = []
            if state.loading:
                extra.append("正在加载")
            if state.retry:
                extra.append("加载失败/需重试")
            extra.append(f"可见 {len(cards)} 张卡片")
            return f"职位列表（{'，'.join(extra)}）"
        if query(root, id=CHAT_INPUT) is not None:
            return "聊天页"
        buttons = self.detail_buttons(root)
        if buttons:
            btn_texts = [t for node in buttons for t in button_labels(node)]
            suffix = f"（按钮：{'/'.join(dict.fromkeys(btn_texts))}）" if btn_texts else ""
            return f"职位详情页{suffix}"
        if any(query(root, id=item) is not None for item in MEDIA_IDS):
            return "图片/相册选择页"
        texts = []
        for node in root.iter("node"):
            text = (node.get("text") or "").strip()
            if text and text not in texts:
                texts.append(text[:30])
                if len(texts) >= 5:
                    break
        snippet = f"（可见文本：{' / '.join(texts)}）" if texts else ""
        return f"其他或弹窗页面{snippet}"

    def _timeout_context(self):
        return f"｜当前页面：{self._describe_screen(self._last_root)}"

    def _reduce_job_advance(self):
        self._job_advance_scale = max(.35, self._job_advance_scale * .6)
        self.checkpoint.scroll_scale = self._job_advance_scale

    @staticmethod
    @contextmanager
    def _measure(timings, label):
        started = time.monotonic()
        try:
            yield
        finally:
            timings.setdefault(label, _Duration()).add(time.monotonic() - started)

    def _adb_call(self, operation, *args, ui_step=None, transition=False, **kwargs):
        if operation in ("tap", "back", "swipe_short"):
            kwargs["settle"] = 0
        started = time.monotonic()
        try:
            return getattr(self.adb, operation)(*args, **kwargs)
        finally:
            duration = time.monotonic() - started
            self._adb_times.setdefault(operation, _Duration()).add(duration)
            if ui_step is not None:
                self._ui_times.setdefault(ui_step, _Duration()).add(duration)

    def _report_timings(self, duration):
        self.log(f"本次流程耗时 {duration:.3f} 秒")
        if self._phase_times:
            self.log("各阶段耗时（含 ADB 与等待，计入超时和中断）")
            for label, timing in self._phase_times.items():
                self.log(f"  {label}　{timing.describe()}")
        if self._adb_times:
            self.log("ADB 操作与轮询耗时（已计入各阶段）")
            for operation, timing in self._adb_times.items():
                self.log(f"  {ADB_TIMING_LABELS.get(operation, operation)}　{timing.describe()}")
        if self._ui_times:
            self.log("各步骤读取控件耗时（含失败与重试）")
            for step, timing in self._ui_times.items():
                self.log(f"  {TIMING_STEPS.get(step, step)}　{timing.describe()}")
        if self._component_transitions:
            self.log("手机组件等待界面稳定的次数（已计入读取与重试耗时）")
            for reason, count in self._component_transitions.items():
                self.log(f"  {COMPONENT_TRANSITION_LABELS.get(reason, '界面过渡')}　{count} 次")

    @staticmethod
    def validate_config(config, *, for_delivery=False):
        if config["actions"].get("quick_phrase"):
            raise ValueError("常用语功能暂未完成实机验证，请先关闭该选项")
        if config["actions"].get("image"):
            _image_indices(config)
        ai_enabled = config.get('ai', {}).get('enabled', False)
        filters = effective_filters(config.get("filters", {}), ai_enabled=ai_enabled)
        for prefix, label in KEYWORD_SCOPES:
            if filters.get(f"{prefix}include_enabled") and not any(
                keyword.strip() for keyword in filters.get(f"{prefix}include_keywords", [])
            ):
                raise ValueError(f"开启{label}正向筛选后，请至少添加一个关键词")
        if ai_enabled and for_delivery:
            raise ValueError('AI 必须经过桌面分析及程序放行入口，不能直接运行普通投递')

    def _dismiss_contact_quota_reminder(self, root):
        title = query(root, id="tv_title", text="温馨提示")
        description = query(root, id="tv_desc_out")
        if title is None or description is None:
            self._quota_reminder_tapped = False
            if self._quota_target is not None:
                self._quota_target.matches(None, root)
            return False

        message = description.get("text", "")
        reminder = CONTACT_QUOTA_REMINDER.fullmatch(message.strip())
        container = query(root, id="btn_container_view")
        if reminder is None:
            if container is not None:
                raise RuntimeError("遇到未识别的 BOSS 直聘提示，请在手机上确认后继续投递")
            self._quota_reminder_tapped = False
            return False
        if int(reminder["remaining"]) == 0:
            raise RuntimeError("BOSS 直聘提示今日沟通次数已用尽")
        if self._quota_reminder_tapped:
            return True

        groups = queries(container, "ll_buttons") if container is not None else []
        if len(groups) != 1:
            raise RuntimeError("未确认 BOSS 直聘沟通提示的按钮区域，请在手机上处理")
        buttons = [node for node in groups[0].iter("node")
                   if node.get("text") == "好" and node.get("clickable") == "true"
                   and node.get("enabled") == "true" and rect(node) is not None]
        if len(buttons) != 1:
            raise RuntimeError("未确认 BOSS 直聘沟通提示的可点击按钮，请在手机上处理")
        if self._quota_target is not None and not self._quota_target.matches(buttons[0], root):
            return True
        self._adb_call("tap", *middle(buttons[0]))
        self._quota_reminder_tapped = True
        self.log(f"已确认 BOSS 直聘沟通提示：{message}")
        return True

    def ui_samples(self, deadline, interval=None, *, image_wait=None, step=None, dismiss_reminders=True):
        if interval is None:
            interval = COMPONENT_POLL_INTERVAL if self._component_mode else self.timing["poll_interval"]
        elif self._component_mode:
            interval = min(interval, COMPONENT_POLL_INTERVAL)
        retries = 0
        reported_retry = False
        read_budget = COMPONENT_POLL_INTERVAL if self._component_mode else 0
        read_options = {'wait_for_scroll': True} if self._component_mode and step in ('job_scroll', 'album_list', 'detail_scroll') else {}
        started = time.monotonic()
        next_report = started + IMAGE_WAIT_LOG_INTERVAL
        self._last_root = None
        self._last_dump_error = None
        if image_wait is not None:
            self.log(f"图片发送：等待{image_wait}…")
        while (now := time.monotonic()) < deadline:
            self.adb.check_stop()
            if image_wait is not None and now >= next_report:
                self.log(f"图片发送：仍在等待{image_wait}，已用时 {now - started:.1f} 秒")
                next_report = now + IMAGE_WAIT_LOG_INTERVAL
            remaining = deadline - now
            if self._component_mode and remaining < read_budget:
                break
            try:
                per_read_limit = min(4.0, self.timing["ui_dump_timeout"]) if self._component_mode else self.timing["ui_dump_timeout"]
                root = self._adb_call("dump_ui", ui_step=step,
                                      timeout=min(per_read_limit, remaining), **read_options)
            except TransientUiDumpError as exc:
                self._last_dump_error = str(exc)
                remaining = deadline - time.monotonic()
                if self._component_mode:
                    if remaining <= 0:
                        break
                    delay = min(COMPONENT_POLL_INTERVAL, remaining)
                else:
                    if retries >= len(self.ui_dump_retry_delays) or remaining <= self.ui_dump_retry_delays[retries]:
                        raise
                    delay = self.ui_dump_retry_delays[retries]
                if isinstance(exc, ComponentUiTransition):
                    self._component_transitions[exc.reason] = self._component_transitions.get(exc.reason, 0) + 1
                elif not reported_retry:
                    self.log(f"手机界面抓取暂时失败，正在重试：{exc}")
                    reported_retry = True
                self._adb_call("wait", delay)
                retries += 1
                continue
            except AdbTimeoutError as exc:
                self._last_dump_error = str(exc) or "ADB 读取界面超时"
                root = None
            except UiDumpError as exc:
                self._last_dump_error = str(exc)
                # The reader wraps its socket deadline in UiDumpError. A read
                # that consumed this page's remaining budget is a page timeout,
                # not evidence that the phone disconnected.
                if (self._component_mode and isinstance(exc.__cause__, TimeoutError)
                        and time.monotonic() >= deadline):
                    break
                raise
            else:
                retries = 0
                reported_retry = False
                self._last_dump_error = None
                if self._component_mode:
                    read_budget = max(read_budget, time.monotonic() - now)

            if root is not None and time.monotonic() < deadline:
                windows = root.findall("node")
                if windows:
                    if len(windows) != 1 or windows[0].get("package") != BOSS_PACKAGE:
                        raise RuntimeError("手机前台不是 BOSS 直聘独立页面，请返回已筛选的职位列表后重试")
                    if self._component_mode:
                        for attr in ("window-id", "scroll-sequence", "touch-slop"):
                            if (value := root.get(attr)) is not None:
                                windows[0].set(attr, value)
                    self._last_root = windows[0]
                    if not dismiss_reminders or not self._dismiss_contact_quota_reminder(windows[0]):
                        yield windows[0]

            remaining = deadline - time.monotonic()
            if remaining > 0:
                # A slow XML capture already spaces checks; do not append another fixed pause.
                delay = max(0, interval - (time.monotonic() - now))
                if delay:
                    self._adb_call("wait", min(delay, remaining))

    def _new_stable_target(self):
        min_stable = COMPONENT_STABLE_WINDOW if getattr(self.adb, "ui_reader", None) is not None else 0.0
        return _StableTarget(min_stable_s=min_stable)

    def wait_node(self, label, *, id=None, text=None, contains=None, with_root=False,
                  require_enabled=False, report_image_wait=False, step=None):
        image_wait = label if report_image_wait else None
        deadline = time.monotonic() + self.timeout
        stable = self._new_stable_target() if self._component_mode and require_enabled else None
        for root in self.ui_samples(deadline, image_wait=image_wait, step=step):
            node = query(root, id=id, text=text, contains=contains)
            if stable is not None and not stable.matches(node, root):
                continue
            if node is not None and (not require_enabled or node.get("enabled") != "false"):
                return (node, root) if with_root else node
        raise UiTimeoutError("等待超时：" + label + self._timeout_context())

    def click(self, label, *, id=None, text=None, contains=None, wait_step=None, transition=True):
        started = time.monotonic()
        node = self.wait_node(f"「{label}」控件", id=id, text=text, contains=contains,
                              require_enabled=True, report_image_wait=True, step=wait_step)
        self._adb_call("tap", *middle(node), transition=transition)
        self.log(f"点击：{label}（耗时 {time.monotonic() - started:.1f} 秒）")

    @staticmethod
    def detail_buttons(root):
        buttons = [node for id in DETAIL_BUTTONS for node in queries(root, id)]
        bar = query(root, id="bottom_action_view")
        if bar is not None:
            covered = {child for existing in buttons for child in existing.iter("node")}
            for node in bar.iter("node"):
                if node is bar or node in covered or node.get("clickable") != "true" or rect(node) is None:
                    continue
                if any( existing in set(node.iter("node")) for existing in buttons ):
                    continue
                labels = button_labels(node)
                if GREETING_LABEL in labels or any(_is_contacted_label(label) for label in labels):
                    buttons.append(node)
                    covered.update(node.iter("node"))
        if not buttons:
            return buttons
        lst = query(root, id="rv_list")
        if lst is not None:
            list_nodes = set(lst.iter("node"))
            buttons = [node for node in buttons if node not in list_nodes]
        return buttons

    @classmethod
    def inspect_detail_communication(cls, root):
        """Return (state, label, button, verified_detail, from_button).

        States:
        - 'contacted': explicit '继续沟通' / '已沟通' detected -> must skip, never greet.
        - 'greet': enabled '立即沟通' button confirmed and no contacted status present.
        - 'unavailable': detail communication button carries another non-greeting label.
        - 'pending': detail communication controls not yet loaded or still disabled.
        """
        buttons = cls.detail_buttons(root)
        candidate = None
        pending_greeting = False
        other_labels = []
        for node in buttons:
            labels = button_labels(node)
            for label in labels:
                if _is_contacted_label(label):
                    return ("contacted", label, None, True, True)
            if GREETING_LABEL in labels:
                if node.get("enabled") != "false":
                    if candidate is None:
                        candidate = node
                else:
                    pending_greeting = True
                continue
            other_labels.extend(label for label in labels if label not in other_labels)
        if candidate is not None:
            return ("greet", GREETING_LABEL, candidate, True, True)
        if pending_greeting:
            return ("pending", "", None, True, True)
        if other_labels:
            return ("unavailable", other_labels[0], None, True, True)

        # 列表尚未消失时，不用列表卡片里的文字判定详情页沟通状态；详情页本身的 rv_list 之外（如底部栏）仍需检查。
        lst = query(root, id="rv_list")
        list_nodes = set(lst.iter("node")) if lst is not None else set()
        has_detail_bar = query(root, id="bottom_action_view") is not None
        for node in root.iter("node"):
            if node in list_nodes or rect(node) is None:
                continue
            for attribute in ("text", "content-desc"):
                value = unicodedata.normalize("NFKC", node.get(attribute, "")).strip()
                if value in CONTACTED_LABELS:
                    return ("contacted", value, None, bool(buttons) or has_detail_bar, False)
        return ("pending", "", None, False, False)

    @classmethod
    def job_list_cards(cls, root):
        if (query(root, id=CHAT_INPUT) is not None
                or cls.detail_buttons(root)
                or query(root, id="bottom_action_view") is not None):
            return None
        if query(root, id="rv_list") is None:
            return None
        cards = list_cards(root)
        if not cards and any(query(root, id=id) is not None for id in MEDIA_IDS):
            return None
        return cards

    @staticmethod
    def _card_view(cards):
        return tuple((card["key"], card["bounds"]) for card in cards)

    @classmethod
    def _job_list_sample(cls, root, cards, state):
        details = tuple((card['complete'], card['salary'], tuple(card['requirements'])) for card in cards)
        return (root.get('window-id'), root.get('scroll-sequence'), cls._card_view(cards), details, state.token)

    def wait_job_list(self, *, require_cards=False, step="job_list", previous_view=None,
                      previous_cards=None, minimum_motion=0, expected_anchor=None):
        started = time.monotonic()
        previous_sample = None
        loading_reported = False
        anchor_missing = False
        missing_since = None
        for root in self.ui_samples(started + self.timeout, step=step):
            cards = self.job_list_cards(root)
            if cards is not None:
                self._job_viewport = rect(query(root, id="rv_list"))
                if (slop := root.get("touch-slop", "")).isdigit():
                    self._job_touch_slop = int(slop)
                state = job_list_state(root)
                self._job_list_end = state.end
                if state.loading:
                    if not loading_reported:
                        self.log("职位列表正在加载，等待加载完成后再读取")
                        self._reduce_job_advance()
                        loading_reported = True
                    previous_sample = None
                    missing_since = None
                    continue
                if state.retry:
                    raise UiTimeoutError("职位列表加载失败，请在手机上处理网络或重试提示后继续")
            if cards is None or (not cards and not self._job_list_end):
                previous_sample = None
                missing_since = None
                continue
            if previous_view is None and not loading_reported:
                return cards

            view = self._card_view(cards)
            sample = self._job_list_sample(root, cards, state)
            stable = sample == previous_sample
            previous_sample = sample

            expected = find_anchor(cards, expected_anchor)
            anchor_missing = expected_anchor is not None and expected is None
            if anchor_missing:
                # Loading/rebinding may temporarily remove the target. Wait briefly
                # for stability; if it still does not reappear but readable unread
                # cards (or list end) are present, smoothly continue instead of aborting.
                now = time.monotonic()
                if missing_since is None:
                    missing_since = now
                fallback_ready = (
                    self._job_list_end
                    or any(card["complete"] and card["key"] not in self.checkpoint.processed for card in cards)
                )
                if stable and fallback_ready and (now - missing_since) >= min(1.5, self.timeout * 0.25):
                    self._reduce_job_advance()
                    self.log("原锚点卡片未再出现，已平滑衔接当前列表中的未读职位")
                    return cards
                continue
            missing_since = None

            motion = observed_list_motion(previous_cards or (), cards)
            readable_target = expected is not None and expected["complete"]
            new_readable = any(card["complete"] and card["key"] not in self.checkpoint.processed
                               for card in cards) if expected_anchor is None else readable_target
            progressed = (previous_cards is None and view != previous_view) or new_readable
            progressed = progressed or (motion is not None and abs(motion) >= minimum_motion)
            if stable and (progressed or self._job_list_end):
                return cards
        if previous_view is not None:
            self._reduce_job_advance()
            if anchor_missing:
                raise UiTimeoutError("加载等待后仍未能确认待检查的职位卡，已停止继续滑动以避免漏读" + self._timeout_context())
            raise UiTimeoutError("职位列表仍在加载或滚动暂无明显进展，已停止继续滑动，请检查手机后继续" + self._timeout_context())
        raise UiTimeoutError("未确认职位列表，请在手机上打开已筛选的职位列表" + self._timeout_context())

    def next_card(self, cards=None):
        """Consume readable cards, then move the next unread card into the reading area."""
        max_scrolls = int(self.cfg["run"].get("max_scroll_attempts", 20))
        previous_view = None
        pending = None
        pending_unread = False
        previous_cards = None
        minimum_motion = 0
        for scrolled in range(max_scrolls + 1):
            if cards is None:
                cards = self.wait_job_list(step="job_scroll" if scrolled else "job_list",
                                           previous_view=previous_view, previous_cards=previous_cards,
                                           minimum_motion=minimum_motion,
                                           expected_anchor=pending if pending_unread else None)
            viewport = next((c.get("viewport") for c in cards if c.get("viewport")), self._job_viewport)
            if viewport is None:
                raise RuntimeError("未读取到职位列表可用区域，无法安全滑动")
            anchored = find_anchor(cards, pending)
            if pending_unread and anchored is None:
                pending = None
                pending_unread = False
            idx = next((i for i, c in enumerate(cards) if c["key"] == self.checkpoint.anchor), None)
            candidates = cards[idx + 1:] + cards[:idx] if idx is not None else cards
            target = next((c for c in candidates if c["complete"] and c["key"] not in self.checkpoint.processed), None)
            pending_incomplete = pending_unread and anchored is not None and not anchored["complete"]
            if target is not None and not pending_incomplete:
                return target, cards
            if self._job_list_end and not any(c["key"] not in self.checkpoint.processed for c in cards):
                return None, None
            if scrolled == max_scrolls:
                break
            plan = plan_job_swipe(cards, self.checkpoint.processed, viewport,
                                  component=self._component_mode, anchor=pending,
                                  touch_slop=self._job_touch_slop, advance_scale=self._job_advance_scale)
            self._refresh_component_if_aging()
            self.log(f"匀速拖动 {abs(plan.start - plan.end)} 像素，计划用时 {plan.duration / 1000:.2f} 秒；等待加载和可读状态")
            self._adb_call("swipe", plan.x, plan.start, plan.x, plan.end, duration=plan.duration)
            pending, pending_unread = plan.anchor, plan.unread_anchor
            previous_view = self._card_view(cards)
            previous_cards = cards
            minimum_motion = max(self._job_touch_slop or 8, abs(plan.start - plan.end) * .15)
            cards = None
        raise UiTimeoutError("待检查职位尚未进入完整可读区域，已暂停继续滑动，请检查手机列表后继续")

    def _refresh_component_if_aging(self):
        reader = getattr(self.adb, "ui_reader", None)
        refresh = getattr(reader, "refresh_if_aging", None)
        if callable(refresh):
            refresh()

    def open_job(self, card, *, deadline=None, dismiss_reminders=True):
        self._refresh_component_if_aging()
        if self._component_mode:
            previous = None
            for root in self.ui_samples(deadline if deadline is not None else time.monotonic() + self.timeout,
                                        step="job_detail", dismiss_reminders=dismiss_reminders):
                cards = self.job_list_cards(root) or ()
                current = next((item for item in cards if item["key"] == card["key"] and item["complete"]), None)
                signature = (root.get("window-id"), current["bounds"]) if current is not None else None
                if signature is not None and signature == previous:
                    card = current
                    break
                previous = signature
            else:
                raise UiTimeoutError("职位卡位置尚未稳定，无法打开详情" + self._timeout_context())
        x1, y1, x2, y2 = card["bounds"]
        self.log("进入职位：" + card["title"] + " | " + card["company"])
        self._adb_call("tap", (x1 + x2) // 2, (y1 + y2) // 2, transition=True)

    def greeting_button(self, *, verify=None):
        """仅识别职位详情页中可用的「立即沟通」按钮；显示「继续沟通」等状态时直接跳过。"""
        self._verified_detail_skip = False
        self._last_skip_button = ""
        stable = self._new_stable_target() if self._component_mode else None
        for root in self.ui_samples(time.monotonic() + self.timeout, step="job_detail",
                                    dismiss_reminders=verify is None):
            if verify is not None:
                verify(root)
            state, label, candidate, verified_detail, from_button = self.inspect_detail_communication(root)
            if state == "greet":
                if stable is not None:
                    if stable.matches(candidate, root):
                        return candidate
                    continue
                return candidate
            if stable is not None:
                stable.matches(None, root)
            if state in ("contacted", "unavailable"):
                self._verified_detail_skip = verified_detail and query(root, id=CHAT_INPUT) is None
                self._last_skip_button = label
                if from_button:
                    self.log(f"跳过职位：按钮为 {label}")
                else:
                    self.log(f"跳过职位：{label}")
                return None
        self.log(f"跳过职位：等待 {self.timeout:g} 秒仍未检测到可用的立即沟通按钮")
        return None

    def open_attachment_menu(self):
        if self._component_mode:
            attachment = self.wait_node("聊天附件按钮", id="mMoreIcon", require_enabled=True,
                                        step="attachment_menu")
            self._adb_call("tap", *middle(attachment), transition=True)
            return
        if self._attachment_point is not None:
            point = self._attachment_point
            self._attachment_point = None
            self._adb_call("tap", *point)
            return
        # 兼容未暴露附件图标的聊天界面。
        w, h = self.adb.size
        self._adb_call("tap", round(w * 1135 / 1240), round(h * 2667 / 2772))

    def open_album_picker(self):
        with self._measure(self._phase_times, "打开图片菜单"):
            self.click("图片", id="mTextView", text="图片", wait_step="attachment_menu")
        with self._measure(self._phase_times, "打开相册图片列表"):
            started = time.monotonic()
            deadline = started + self.timeout
            stable = self._new_stable_target() if self._component_mode else None
            target = None
            for root in self.ui_samples(deadline, image_wait="「相册图片」控件", step="image_menu"):
                node = query(root, id="mGalleryTextView")
                if node is None:
                    node = query(root, text="相册图片")
                if stable is not None and not stable.matches(node, root):
                    continue
                if node is not None and node.get("enabled") != "false":
                    target = node
                    break
            if target is None:
                raise UiTimeoutError("等待超时：「相册图片」控件" + self._timeout_context())
            self._adb_call("tap", *middle(target), transition=True)
            self.log(f"点击：相册图片（耗时 {time.monotonic() - started:.1f} 秒）")
        with self._measure(self._phase_times, "打开所有媒体列表"):
            self.click("所有媒体", id="tv_title", text="所有媒体", wait_step="media_menu")

    @staticmethod
    def album_key(name):
        return "".join(unicodedata.normalize("NFKC", name).casefold().split())

    @staticmethod
    def album_scroll_bounds(root, entry):
        parents = {child: parent for parent in root.iter("node") for child in parent}
        ancestor = parents.get(entry)
        while ancestor is not None:
            bounds = rect(ancestor)
            if bounds is not None and ancestor.get("scrollable") == "true":
                return bounds
            ancestor = parents.get(ancestor)
        return None

    def select_album(self):
        album_name = self.cfg["image"].get("album", "My Documents")
        wanted = self.album_key(album_name)
        if not wanted:
            raise RuntimeError("请指定手机相册名")

        seen_names = {}
        previous_view = None
        unchanged = 0
        scrolls = 0
        wait_for_scroll = 0
        stable = self._new_stable_target() if self._component_mode else None
        started = time.monotonic()
        for root in self.ui_samples(started + self.timeout, step="album_list",
                                    image_wait=f"相册「{album_name}」"):
            entries = queries(root, ALBUM_IDS[0]) or queries(root, ALBUM_IDS[1])
            visible = [(node, unicodedata.normalize("NFKC", node.get("text") or node.get("content-desc", "")))
                       for node in entries]
            if not visible:
                if stable is not None:
                    stable.matches(None, root)
                continue
            matches = []
            for node, name in visible:
                if name.strip() and len(seen_names) < 6:
                    seen_names.setdefault(name.strip()[:60], None)
                if wanted in (self.album_key(name), self.album_key(ALBUM_COUNT_SUFFIX.sub("", name))):
                    matches.append(node)
            if len(matches) > 1:
                raise RuntimeError(f"手机上有重名相册「{album_name}」，无法确认要发送图片的相册")
            if stable is not None:
                stable_album = stable.matches(matches[0] if matches else None, root)
                if matches and not stable_album:
                    continue
            if matches:
                self._adb_call("tap", *middle(matches[0]), transition=True)
                self.log(f"图片发送：已点击相册「{album_name}」（耗时 {time.monotonic() - started:.1f} 秒）")
                return

            view = tuple((name, rect(node)) for node, name in visible)
            if view == previous_view:
                if time.monotonic() < wait_for_scroll:
                    continue
                unchanged += 1
                if unchanged >= 2:
                    break
            else:
                unchanged = 0
            previous_view = view

            bounds = self.album_scroll_bounds(root, entries[0])
            if bounds is not None:
                if scrolls >= MAX_ALBUM_SCROLLS:
                    break
                scrolls += 1
                self.log(f"图片发送：查找相册「{album_name}」，第 {scrolls}/{MAX_ALBUM_SCROLLS} 次滑动")
                left, top, right, bottom = bounds
                height = bottom - top
                positions = sorted(rect(node)[1] for node, _ in visible)
                spans = [b - a for a, b in zip(positions, positions[1:]) if b > a]
                row = min(spans) if spans else height / 3
                distance = min(height * .7, max(row, positions[-1] - positions[0]))
                if not self._component_mode:
                    distance = min(distance * .5, height * .3)
                margin = max(12, round(height * .08))
                distance = min(round(distance), height - 2 * margin)
                if distance < 2:
                    raise RuntimeError("相册列表可用区域太小，无法安全滑动")
                start_y = bottom - margin
                speed = height * (.85 if self._component_mode else .2)
                duration = max(280, min(2500, round(distance / speed * 1000)))
                self._adb_call("swipe", (left + right) // 2, start_y,
                               (left + right) // 2, start_y - distance, duration=duration)
                if self._component_mode:
                    wait_for_scroll = time.monotonic() + COMPONENT_UNCHANGED_WINDOW

        detail = "已识别到：" + "、".join(seen_names) if seen_names else "未识别到相册列表项"
        raise UiTimeoutError(f"找不到手机相册「{album_name}」；{detail}")

    def _read_image_grid(self):
        _, root = self.wait_node("图片缩略图", id="media_thumbnail", with_root=True,
                                 require_enabled=self._component_mode, report_image_wait=True, step="image_grid")
        checks = sorted(queries(root, "check_view"), key=lambda node: (rect(node)[1], rect(node)[0]))
        return root, checks

    def select_image(self, *, include_original=False):
        indices = _image_indices(self.cfg)
        started = time.monotonic()
        root, checks = self._read_image_grid()
        targets = []
        for index in indices:
            if index > len(checks):
                raise RuntimeError(f"当前界面找不到第 {index} 张图片的勾选框")
            node = checks[index - 1]
            if node.get("enabled") == "false":
                raise RuntimeError(f"当前界面第 {index} 张图片不可勾选")
            targets.append(middle(node))
        self.log(f"图片发送：正在勾选照片序号 {'、'.join(map(str, indices))}")
        initial_bounds = [rect(node) for node in checks] if self._component_mode else None
        for index, point in enumerate(targets):
            if self._component_mode and index:
                fresh_root, fresh_checks = self._read_image_grid()
                if (fresh_root.get("window-id") != root.get("window-id")
                        or [rect(node) for node in fresh_checks] != initial_bounds):
                    raise RuntimeError("勾选照片后缩略图位置已变化，无法确认下一张图片")
                if fresh_checks[indices[index] - 1].get("enabled") == "false":
                    raise RuntimeError(f"当前界面第 {indices[index]} 张图片不可勾选")
            self._adb_call("tap", *point)
        self.log(f"图片发送：已点击 {len(targets)} 个勾选框（耗时 {time.monotonic() - started:.1f} 秒）")
        if not self._component_mode and include_original and self.cfg["image"].get("original", True):
            original = query(root, id="originalLayout")
            if original is not None and original.get("enabled") != "false":
                self._adb_call("tap", *middle(original))
                self.log("图片发送：已在同一相册页点击原图")
                return True
        return False

    @staticmethod
    def chat_without_picker(root):
        return (query(root, id=CHAT_INPUT) is not None
                and all(query(root, id=media_id) is None for media_id in MEDIA_IDS))

    @staticmethod
    def _check_multiselect_count(button, expected):
        if expected == 1:
            return
        counts = {int(match["count"]) for match in _confirmation_label_matches(button) if match["count"]}
        if counts and counts != {expected}:
            shown = "、".join(str(count) for count in sorted(counts))
            raise RuntimeError(f"手机显示已选 {shown} 张图片，配置要求 {expected} 张")

    @staticmethod
    def preview_confirm_button(root):
        buttons = []
        for node in queries(root, "button_apply"):
            if node.get("enabled") == "false":
                continue
            if any(_confirmation_label_matches(node)):
                buttons.append(node)
        return buttons[0] if len(buttons) == 1 else None

    def confirm_image(self, *, original_selected=False):
        expected_count = len(_image_indices(self.cfg))
        if self.cfg["image"].get("original", True) and not original_selected:
            with self._measure(self._phase_times, "单独选择原图"):
                self.click("原图", id="originalLayout", wait_step="image_original", transition=False)
        with self._measure(self._phase_times, "顶部确认"):
            started = time.monotonic()
            top = self.wait_node("顶部确定按钮", id="button_preview", require_enabled=True,
                                 report_image_wait=True, step="image_top")
            self._check_multiselect_count(top, expected_count)
            self._adb_call("tap", *middle(top), transition=True)
            self.log(f"点击：顶部确定（耗时 {time.monotonic() - started:.1f} 秒）")
        with self._measure(self._phase_times, "等待预览并确认发送"):
            started = time.monotonic()
            stable = self._new_stable_target() if self._component_mode else None
            for root in self.ui_samples(started + self.timeout, step="image_preview",
                                        image_wait="预览页确认按钮或聊天页"):
                if self.chat_without_picker(root):
                    if stable is None or stable.matches(query(root, id=CHAT_INPUT), root):
                        return False
                    continue
                button = self.preview_confirm_button(root)
                if stable is not None and not stable.matches(button, root):
                    continue
                if button is not None:
                    self._check_multiselect_count(button, expected_count)
                    self._adb_call("tap", *middle(button), transition=True)
                    self.log(f"已点击预览页确认发送（耗时 {time.monotonic() - started:.1f} 秒）")
                    break
            else:
                raise UiTimeoutError("等待超时：未出现可用的预览页确认按钮，也未回到聊天页" + self._timeout_context())

        with self._measure(self._phase_times, "发送后等待聊天页"):
            started = time.monotonic()
            stable = self._new_stable_target() if self._component_mode else None
            for root in self.ui_samples(started + self.timeout, step="image_sent",
                                        image_wait="发送后返回聊天页"):
                chat = query(root, id=CHAT_INPUT) if self.chat_without_picker(root) else None
                if stable is not None and not stable.matches(chat, root):
                    continue
                if chat is not None:
                    self.log(f"图片发送：已回到聊天页（耗时 {time.monotonic() - started:.1f} 秒）")
                    return True
            raise UiTimeoutError("等待超时：确认发送后未回到聊天页" + self._timeout_context())

    def send_image(self):
        self._refresh_component_if_aging()
        started = time.monotonic()
        self.log("图片发送：正在打开聊天附件菜单…")
        try:
            with self._measure(self._phase_times, "打开聊天附件菜单"):
                self.open_attachment_menu()
            self.open_album_picker()
            with self._measure(self._phase_times, "查找并打开指定相册"):
                self.select_album()
            with self._measure(self._phase_times, "读取缩略图并勾选图片或原图"):
                original_selected = self.select_image(include_original=True)
            return self.confirm_image(original_selected=original_selected)
        finally:
            self.log(f"图片发送阶段总耗时 {time.monotonic() - started:.1f} 秒")

    def recover_to_list(self, card, *, from_chat=False, from_details=False):
        """已确认页面时直接返回，使用新抓取的列表核对原职位。"""
        deadline = time.monotonic() + max(12, self.timeout)
        backs = 0
        checked_changed_list = False
        changed_view = None
        changed_at = 0
        wait_same_page_until = 0
        back_from = "chat" if from_chat else "detail" if from_details else None
        check_chat_transition = from_chat
        check_detail_transition = from_details
        loading_reported = False
        previous_sample = None
        if from_chat or from_details:
            self._adb_call("back")
            backs = 1
            wait_same_page_until = time.monotonic() + COMPONENT_UNCHANGED_WINDOW
        for root in self.ui_samples(deadline, step="return_list"):
            cards = self.job_list_cards(root)
            if cards is not None:
                self._job_viewport = rect(query(root, id="rv_list"))
                if (slop := root.get("touch-slop", "")).isdigit():
                    self._job_touch_slop = int(slop)
                state = job_list_state(root)
                self._job_list_end = state.end
                if state.loading:
                    if not loading_reported:
                        self.log("职位列表正在加载，等待加载完成后再读取")
                        self._reduce_job_advance()
                        loading_reported = True
                    previous_sample = None
                    checked_changed_list = False
                    changed_view = None
                    continue
                if state.retry:
                    raise UiTimeoutError("职位列表加载失败，请在手机上处理网络或重试提示后继续")
                if any(item["key"] == card["key"] for item in cards):
                    if self._component_mode or loading_reported:
                        sample = self._job_list_sample(root, cards, state)
                        stable = sample == previous_sample
                        previous_sample = sample
                        if not stable:
                            continue
                    return cards
                previous_sample = None
                if self._component_mode:
                    view = self._card_view(cards)
                    now = time.monotonic()
                    if view != changed_view:
                        changed_view, changed_at = view, now
                    if now - changed_at < COMPONENT_UNCHANGED_WINDOW:
                        continue
                if checked_changed_list:
                    self.log("返回后职位列表已变化，已按当前列表重新衔接")
                    return cards
                checked_changed_list = True
                continue
            checked_changed_list = False
            changed_view = None
            previous_sample = None
            in_chat = query(root, id=CHAT_INPUT) is not None
            in_details = bool(self.detail_buttons(root)) or query(root, id="bottom_action_view") is not None
            if self._component_mode:
                if in_chat:
                    page = "chat"
                elif in_details:
                    page = "detail"
                elif any(query(root, id=id) is not None for id in MEDIA_IDS):
                    page = "picker"
                else:
                    continue  # Never send another back on an unrecognized intermediate screen.
                if page == back_from and time.monotonic() < wait_same_page_until:
                    continue
                back_from = page
            if check_chat_transition and in_chat:
                # An in-flight transition or a dismissed keyboard can leave chat visible.
                check_chat_transition = False
                continue
            if check_detail_transition:
                check_detail_transition = False
                if in_details:
                    continue
            if backs >= MAX_RECOVERY_BACKS:
                break
            self._adb_call("back")
            backs += 1
            wait_same_page_until = time.monotonic() + COMPONENT_UNCHANGED_WINDOW
            check_chat_transition = in_chat
            check_detail_transition = in_details
        raise UiTimeoutError("限时返回后仍未确认职位列表，已停止投递" + self._timeout_context())

    def keyword_skip_reason(self, card):
        return keyword_skip_reason(self._effective_filters(), card)

    def _effective_filters(self):
        return effective_filters(self.cfg.get('filters', {}), ai_enabled=self.cfg.get('ai', {}).get('enabled', False))

    def salary_skip_reason(self, card):
        result = salary_result(self._effective_filters(), card)
        return result.reason if result.status != 'match' else None

    def filter_skip_reason(self, card):
        return list_skip_reason(self.cfg.get('filters', {}), card,
                                ai_enabled=self.cfg.get('ai', {}).get('enabled', False))

    def apply_one(self, card):
        self._attachment_point = None
        self._verified_detail_skip = False
        with self._measure(self._phase_times, "打开职位详情并识别沟通按钮"):
            self.open_job(card)
            button = self.greeting_button()
        return self._greet(card, button)

    def apply_open_detail(self, card, *, verify, guard):
        """AI handoff: read current controls and identity without reopening the card."""
        self._attachment_point = None
        self._verified_detail_skip = False
        button = self.greeting_button(verify=verify)
        return self._greet(card, button, guard=guard)

    def _greet(self, card, button, *, guard=nullcontext):
        if button is None:
            self.log("已跳过：" + card["title"])
            return False
        labels = button_labels(button)
        if any(_is_contacted_label(label) for label in labels) or GREETING_LABEL not in labels:
            skip_label = next((label for label in labels if _is_contacted_label(label)),
                              labels[0] if labels else "非立即沟通")
            self._last_skip_button = skip_label
            self.log(f"跳过职位：按钮为 {skip_label}")
            self.log("已跳过：" + card["title"])
            return False

        # 点击立即沟通会触发平台自动发送招呼语。
        self.log("正在点击立即沟通：" + card["title"])
        point = middle(button)
        self.adb.check_stop()
        attempted = False
        try:
            with self._measure(self._phase_times, "点击沟通并确认聊天页"):
                with guard():
                    attempted = True
                    self._adb_call("tap", *point, transition=True)
                _, chat = self.wait_node("聊天输入框", id=CHAT_INPUT, with_root=True,
                                         require_enabled=self._component_mode, step="chat")
                attachment = query(chat, id="mMoreIcon")
                if attachment is not None and attachment.get("enabled") != "false":
                    self._attachment_point = middle(attachment)
        except (UiTimeoutError, AdbTimeoutError) as exc:
            self.log(f"确认招呼时超时：{exc}，当前职位的招呼结果待确认")
            return None
        except (RuntimeError, InterruptedError):
            if attempted:
                self.record_card(card, None)
                self.log("当前职位的招呼结果待确认，请在手机上核对")
            raise

        return True

    def record_card(self, card, result):
        checkpoint = self.checkpoint
        checkpoint.anchor = card["key"]
        checkpoint.processed.add(checkpoint.anchor)
        if result is True:
            checkpoint.success += 1
        elif result is False:
            checkpoint.skipped += 1
            self.log(f"已跳过 {checkpoint.skipped} 个职位，不占用投递名额")
        else:
            checkpoint.unconfirmed += 1
            self.log(f"招呼结果待确认 {checkpoint.unconfirmed} 个，已计入投递上限")

    def complete_delivery(self, card, result):
        """Shared confirmation accounting, image flow and list recovery."""
        checkpoint = self.checkpoint
        limit = int(self.cfg["run"].get("limit", 2))
        self.record_card(card, result)
        from_chat = False
        if result is True:
            with self._measure(self._phase_times, "写入投递统计"):
                self.progress(checkpoint.success, card["title"])
            self.log(f"招呼已确认，成功投递：{checkpoint.success}/{limit}")
            from_chat = True
            if self.cfg["actions"].get("image", False):
                try:
                    confirmed = self.send_image()
                except (RuntimeError, ValueError) as exc:
                    from_chat = False
                    self.log(f"图片未确认：{exc}（招呼已计入成功）")
                else:
                    if confirmed:
                        self.log("图片发送流程完成，已回到聊天页")
                    else:
                        self.log("顶部确认后已回到聊天页，图片送达待核对")
        with self._measure(self._phase_times, "返回并核对职位列表"):
            visible_cards = self.recover_to_list(
                card, from_chat=from_chat, from_details=self._verified_detail_skip
            )
        return visible_cards

    def run(self):
        self.validate_config(self.cfg, for_delivery=True)
        self._phase_times.clear()
        self._adb_times.clear()
        self._ui_times.clear()
        self._component_transitions.clear()
        started = time.monotonic()
        try:
            self._run_delivery()
        finally:
            self._report_timings(time.monotonic() - started)

    def _run_delivery(self):
        limit = int(self.cfg["run"].get("limit", 2))
        checkpoint = self.checkpoint
        visible_cards = None
        if self.resuming:
            with self._measure(self._phase_times, "继续时确认职位列表"):
                visible_cards = self.wait_job_list(require_cards=True)

        while checkpoint.used < limit:
            self.adb.check_stop()

            with self._measure(self._phase_times, "扫描职位列表"):
                card, visible_cards = self.next_card(visible_cards)
            if card is None:
                self.log("职位列表未再出现新的完整职位，已结束本次浏览")
                break
            self.log(
                f"正在检查：{card['title']} | "
                f"已用名额 {checkpoint.used}/{limit}"
            )

            with self._measure(self._phase_times, "判断筛选条件"):
                reason = self.filter_skip_reason(card)
            if reason is not None:
                self.log(f"已跳过：{card['title']}（{reason}）")
                self.record_card(card, False)
                continue
            if contact_status := card.get("contact_status"):
                self.log(f"已跳过：{card['title']}（按钮为 {contact_status}）")
                self.record_card(card, False)
                continue

            result = self.apply_one(card)
            visible_cards = self.complete_delivery(card, result)

        self.log(
            f"本轮完成：成功投递 {checkpoint.success} 个，"
            f"跳过 {checkpoint.skipped} 个，"
            f"结果未确认 {checkpoint.unconfirmed} 个，"
            f"共检查 {checkpoint.used + checkpoint.skipped} 个职位"
        )
