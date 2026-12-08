"""Explicit, non-delivering job-detail collection using the existing UI reader.

Selectors are intentionally narrow. Unknown layouts, clipped text, missing identity
and a stationary scroll are not evidence of a complete JD. No model or filtering
policy is involved here, and the normal delivery workflow does not call this code.
"""
from dataclasses import asdict, dataclass, field
from enum import Enum
import math
import re
import time
import uuid

from .adb_client import AdbTimeoutError
from .list_state import job_list_state
from .uixml import clean_job_title, node_id, query, rect
from .workflow import CHAT_INPUT, DETAIL_BUTTONS, UiTimeoutError, Workflow


class ReadStatus(str, Enum):
    COMPLETE = "complete"
    MISSING = "missing"
    FAILED = "failed"
    UNCONFIRMED = "unconfirmed"


TITLE_IDS = {"tv_position_name", "tv_job_name", "tv_job_title", "job_name"}
COMPANY_IDS = {"tv_company_name", "company_name"}
SALARY_IDS = {"tv_salary_statue", "tv_salary", "job_salary", "tv_job_salary"}
REQUIREMENT_IDS = {"fl_require_info", "job_requirements", "ll_job_require"}
DETAIL_TAG_IDS = {"tv_required_work_exp", "tv_required_degree", "btn_word"}
BODY_IDS = {"tv_job_desc", "tv_job_description", "tv_job_detail", "job_description", "tv_position_detail", "tv_description"}
START_LABELS = {"职位描述", "职位介绍"}
END_LABELS = {"公司介绍", "公司信息", "工作地址", "工作地点", "公司地址", "工商信息", "招聘者", "BOSS信息"}
MISSING_LABELS = {"暂无职位描述", "暂无岗位描述", "该职位暂无描述"}
EXPAND_LABELS = {"展开", "展开全部", "查看全部", "查看完整职位描述"}
NON_BODY_EXPAND_IDS = {"btn_word"}


@dataclass
class FieldRead:
    value: str | list[str]
    status: ReadStatus = ReadStatus.UNCONFIRMED
    source: str = "unknown"


@dataclass
class JobDetailResult:
    job_key: tuple[str, str]
    collection_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: ReadStatus = ReadStatus.UNCONFIRMED
    reason: str = "not_started"
    title: FieldRead = field(default_factory=lambda: FieldRead(""))
    company: FieldRead = field(default_factory=lambda: FieldRead(""))
    salary: FieldRead = field(default_factory=lambda: FieldRead(""))
    requirements: FieldRead = field(default_factory=lambda: FieldRead([]))
    jd: str = ""
    # Only identity-verified snapshots are retained; no cross-job cache exists.
    snapshots: list[dict] = field(default_factory=list)
    scrolls: int = 0
    expansions: list[dict] = field(default_factory=list)
    elapsed_s: float = 0
    return_status: str = "not_requested"
    return_reason: str = ""
    contact_status: str = ""

    def to_dict(self):
        return asdict(self)


def title_matches(detail_title, card_title):
    """Match job title ignoring company name and BOSS badge placeholders, allowing ellipsis truncation."""
    a = clean_job_title(detail_title)
    b = clean_job_title(card_title)
    if not a or not b:
        return False
    if a == b:
        return True
    for truncated, full in ((b, a), (a, b)):
        if truncated.endswith(("…", "...")):
            prefix = re.sub(r"(?:…+|\.{3,})$", "", truncated).strip()
            if len(prefix) >= 2 and full.startswith(prefix):
                return True
    return False


def _label(node):
    return (node.get("text") or node.get("content-desc") or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")


def _visible(node):
    return node.get("visible-to-user") != "false" and rect(node) is not None


def _visible_nodes(node):
    if node.get("visible-to-user") == "false":
        return
    if _visible(node):
        yield node
    for child in node:
        yield from _visible_nodes(child)


def _inside(bounds, viewport):
    return (bounds is not None and viewport is not None
            and viewport[0] <= bounds[0] < bounds[2] <= viewport[2]
            and viewport[1] < bounds[1] < bounds[3] < viewport[3])


def _overlaps(bounds, viewport):
    return (bounds is not None and viewport is not None
            and max(bounds[0], viewport[0]) < min(bounds[2], viewport[2])
            and max(bounds[1], viewport[1]) < min(bounds[3], viewport[3]))


def _texts(node):
    """A labeled accessibility parent can mirror its children: read it once."""
    if node.get("visible-to-user") == "false":
        return []
    children = [item for child in node for item in _texts(child)]
    value = _label(node) if _visible(node) else ""
    if not value:
        return children
    normalized = " ".join(value.split())
    if normalized == " ".join(" ".join(text for _, text in children).split()):
        return [(node, value)]
    if any(normalized == " ".join(text.split()) for _, text in children):
        return children
    return [(node, value), *children]


@dataclass
class DetailSnapshot:
    title: str
    company: str
    salary: str
    requirements: list[str]
    blocks: list[str]
    start: bool
    end: bool
    missing: bool
    blocked: bool
    clipped: bool
    clipped_blocks: list[str]
    head_visible: bool
    tail_visible: bool
    horizontal_clipped: list[str]
    unobserved_blocks: list[str]
    loading: bool
    viewport: tuple | None
    scrollable: bool
    window_id: str | None
    body_bounds: list[tuple] = field(default_factory=list)
    identity_ambiguous: bool = False
    raw_title: str = ""
    comm_state: str = ""
    comm_label: str = ""


def parse_detail(root):
    """Read an explicit JD container, or text between section headings.

    A following *section heading* establishes the end, never a phrase embedded
    inside JD prose. Accessibility can expose a long TextView's whole text with
    clipped bounds: retain that text, but verify its head/tail by scrolling.
    """
    nodes = list(_visible_nodes(root))
    visible = set(nodes)
    parents = {child: parent for parent in root.iter() for child in parent}

    def values(ids):
        return list(dict.fromkeys(_label(node).strip() for node in nodes
                                  if node_id(node) in ids and _label(node).strip()))

    raw_titles = list(dict.fromkeys(_label(node) for node in nodes
                                    if node_id(node) in TITLE_IDS and _label(node).strip()))
    titles = [clean_job_title(t) for t in raw_titles if clean_job_title(t)]
    companies = values(COMPANY_IDS)
    native_body = any(node_id(node) == "tv_description" for node in nodes)
    if native_body and not titles:
        raw_titles = list(dict.fromkeys(_label(node) for node in nodes
                                        if node_id(node) == "tv_title" and _label(node).strip()))
        titles = [clean_job_title(t) for t in raw_titles if clean_job_title(t)]
    if not companies:
        companies = list(dict.fromkeys(text.split(" • ", 1)[0].strip()
                                       for text in values({"tv_boss_title"}) if " • " in text))
    salaries = values(SALARY_IDS)
    tags = list(dict.fromkeys(text for node in nodes if node_id(node) in REQUIREMENT_IDS
                              for _, text in _texts(node)))
    tags.extend(text for text in values(DETAIL_TAG_IDS) if text not in tags)
    headings = [node for node in nodes if _label(node).strip() in START_LABELS
                or (native_body and _label(node).strip() == "职位详情")]
    bodies = [node for node in nodes if node_id(node) in BODY_IDS]
    anchor = headings[0] if headings else bodies[0] if bodies else None
    container = parents.get(anchor) if anchor is not None else None
    while container is not None and container.get("scrollable") != "true":
        container = parents.get(container)
    viewport = rect(container) if container is not None else rect(root)
    # The fixed communication bar must never be part of the readable viewport.
    buttons = [node for node in nodes if node_id(node) in DETAIL_BUTTONS]
    bar = next((node for node in nodes if node_id(node) == "bottom_action_view"), None)
    footer_tops = [rect(node)[1] for node in buttons]
    if bar is not None:
        footer_tops.append(rect(bar)[1])
    if viewport and footer_tops:
        viewport = (*viewport[:3], min(viewport[3], min(footer_tops)))
    scope = list(container.iter("node")) if container is not None else list(root.iter("node"))
    index = {node: i for i, node in enumerate(scope)}
    heading = next((node for node in headings if node in index), None)
    bodies = [node for node in bodies if node in index]
    body_nodes = {child for body in bodies for child in body.iter("node")}
    last_body = max((index[node] for node in body_nodes), default=-1)
    ends = [node for node in scope if node in visible and node not in body_nodes
            and ((_label(node).strip() in END_LABELS
                  and (native_body or (parents.get(node) is parents.get(heading) if heading is not None
                                       else any(parents.get(node) is parents.get(body) for body in bodies))))
                 or (native_body and node_id(node) == "tv_com_name"))
            and index[node] > max(last_body, index.get(heading, -1))]
    end_node = ends[0] if ends else None
    selected = []
    if bodies:
        # Avoid collecting nested aliases twice.
        outer = [node for node in bodies if not any(node in set(other.iter("node")) for other in bodies if other is not node)]
        selected = [item for node in outer for item in _texts(node)]
    elif heading is not None:
        lo, hi = index[heading] + 1, index[end_node] if end_node is not None else len(scope)
        candidates = set(scope[lo:hi])
        for node in scope[lo:hi]:
            if parents.get(node) not in candidates:
                selected.extend(_texts(node))
    blocked = (any(_label(node).strip() in EXPAND_LABELS and node_id(node) not in NON_BODY_EXPAND_IDS for node in nodes)
               or any(text.rstrip().endswith("查看更多") for _, text in selected))
    loading = any(node.get("class", "").endswith("ProgressBar") for node in nodes)
    clipped = any(not _inside(rect(node), viewport) for node, _ in selected)
    blocks = [text for node, text in selected if _overlaps(rect(node), viewport)
              and text.strip() not in MISSING_LABELS | EXPAND_LABELS]
    missing = any(text.strip() in MISSING_LABELS for node, text in selected if _inside(rect(node), viewport))
    content = [(node, text) for node, text in selected if text.strip() not in MISSING_LABELS | EXPAND_LABELS
               and _overlaps(rect(node), viewport)]
    head_visible = bool(content and viewport[1] < min(rect(node)[1] for node, _ in content) < viewport[3])
    tail_visible = bool(content and viewport[1] < max(rect(node)[3] for node, _ in content) < viewport[3])
    horizontal = [text for node, text in content
                  if not viewport[0] <= rect(node)[0] < rect(node)[2] <= viewport[2]]
    comm_state, comm_label, _, _, _ = Workflow.inspect_detail_communication(root)
    return DetailSnapshot(
        titles[0] if titles else "", companies[0] if companies else "", salaries[0] if salaries else "",
        tags, blocks, heading is not None and _inside(rect(heading), viewport),
        end_node is not None and _inside(rect(end_node), viewport), missing, blocked, clipped,
        [text for node, text in selected if not _inside(rect(node), viewport)],
        head_visible, tail_visible, horizontal,
        [text for node, text in selected if not _overlaps(rect(node), viewport)], loading,
        viewport, container is not None, root.get("window-id"), [rect(node) for node, _ in content],
        len(titles) > 1, raw_titles[0] if raw_titles else "", comm_state, comm_label,
    )


def merge_jd(previous, blocks):
    """Merge only a suffix/prefix overlap; never globally remove repeated prose.

    Line boundaries permit one multiline TextView to overlap the next viewport.
    No overlap means an unobserved gap, not permission to concatenate silently.
    """
    current = "\n\n".join(blocks)
    if not previous:
        return current, True
    if not current:
        return previous, True
    old, new = previous.split("\n"), current.split("\n")
    if old == new:
        return previous, True
    overlaps = [count for count in range(min(len(old), len(new)), 0, -1)
                if old[-count:] == new[:count] and any(line.strip() for line in new[:count])]
    # Repeated paragraphs can make multiple alignments possible. Retain the
    # snapshot for inspection rather than erase a potentially genuine repeat.
    if len(overlaps) == 1:
        return "\n".join(old + new[overlaps[0]:]), True
    return previous, False


class JobDetailCollector:
    COMPONENT_STEP_BUDGET = 6.0
    COMMAND_STEP_BUDGET = 18.0

    def __init__(self, workflow):
        self.workflow = workflow
        self.adb = workflow.adb
        self.skip_contacted = False

    def _step_budget(self):
        return self.COMPONENT_STEP_BUDGET if self.workflow._component_mode else self.COMMAND_STEP_BUDGET

    def _stable_snapshot(self, deadline, *, after_scroll=False, expanding=None):
        previous = None
        step = "detail_scroll" if after_scroll else "job_detail"
        for root in self.workflow.ui_samples(deadline, step=step, dismiss_reminders=False):
            self.adb.check_stop()
            # Never interpret list cards, chat text, or modal controls as a JD.
            if self.workflow.job_list_cards(root) is not None or query(root, id=CHAT_INPUT) is not None:
                previous = None
                continue
            snapshot = parse_detail(root)
            if not self.workflow.detail_buttons(root):
                previous = None
                continue
            if expanding is not None and snapshot.blocks == expanding.blocks:
                # A valid action acknowledgement is not proof of content change.
                previous = None
                continue
            signature = (snapshot, tuple((node.get("resource-id"), _label(node), rect(node))
                                         for node in _visible_nodes(root)))
            if signature == previous and not snapshot.loading:
                return snapshot
            previous = signature
        raise UiTimeoutError("职位详情未在限时内稳定")

    def collect(self, card, *, timeout=45, max_scrolls=20, return_to_list=True, open_detail=True):
        """Open exactly one list card. Stop returns partial data without recovery.

        Initially verify title AND company. A persistent title and identical
        body can retain the binding after the company scrolls off screen.
        A window ID alone is never sufficient identity evidence.
        The deadline covers opening and reading; optional return has a separate
        bounded wait and never hides the JD status.
        """
        if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("采集超时必须为正数")
        if type(max_scrolls) is not int or max_scrolls < 0:
            raise ValueError("最大滑动次数必须为非负整数")
        key = (card["title"], card["company"])
        result = JobDetailResult(key)
        for name in ("title", "company", "salary", "requirements"):
            value = card.get(name, [] if name == "requirements" else "")
            setattr(result, name, FieldRead(value, source="list" if open_detail else "expected"))
        started = time.monotonic()
        deadline = started + timeout
        last = None
        stopped = False
        expanding = None
        try:
            self.adb.check_stop()
            # Refresh and verify the requested card before the only permitted tap.
            if open_detail:
                current = None
                missing_since = None
                for root in self.workflow.ui_samples(deadline, dismiss_reminders=False, step="job_list"):
                    cards = self.workflow.job_list_cards(root)
                    if cards is not None:
                        current = next((item for item in cards if item["key"] == key and item["complete"]), None)
                        if current is not None:
                            break
                        if cards:
                            now = time.monotonic()
                            if missing_since is None:
                                missing_since = now
                            elif now - missing_since >= min(3.0, timeout * 0.25):
                                break
                    else:
                        missing_since = None
                if current is None:
                    raise UiTimeoutError("未确认当前列表中的目标职位")
                self.workflow.open_job(current, deadline=deadline, dismiss_reminders=False)
            start_seen = False
            pending_horizontal = set()
            pending_unobserved = set()
            window_id = None
            while True:
                self.adb.check_stop()
                step_deadline = min(deadline, time.monotonic() + self._step_budget())
                snapshot = self._stable_snapshot(
                    step_deadline,
                    after_scroll=result.scrolls > 0,
                    expanding=expanding,
                )
                last = snapshot
                expansion_matches = expanding is not None and self._expanded_matches(expanding, snapshot, key)
                if expanding is not None and not expansion_matches:
                    result.reason = 'expand_identity_unconfirmed'
                    break
                if not expansion_matches and not self._bound_to_job(snapshot, key, result):
                    result.reason = "identity_mismatch" if snapshot.title else "identity_unconfirmed"
                    break
                if result.snapshots and snapshot.window_id != window_id:
                    result.reason = "window_changed"
                    break
                window_id = snapshot.window_id
                for name in ("title", "company", "salary", "requirements"):
                    value = getattr(snapshot, name)
                    if value:
                        previous = getattr(result, name)
                        if name == "requirements" and previous.source == "detail":
                            # Header tags naturally leave the viewport during a
                            # vertical scroll; retain the already observed tags.
                            if set(value).issubset(previous.value):
                                continue
                        if name != "company" and previous.source == "detail" and previous.value != value:
                            result.reason = "metadata_changed"
                            return result
                        setattr(result, name, FieldRead(value, ReadStatus.COMPLETE, "detail"))
                previous_snapshot = result.snapshots[-1] if result.snapshots else None
                result.snapshots.append(asdict(snapshot))
                if self.skip_contacted and snapshot.comm_state in ("contacted", "unavailable"):
                    result.contact_status = snapshot.comm_label or snapshot.comm_state
                    result.reason = (
                        "already_contacted" if snapshot.comm_state == "contacted" else "greeting_unavailable"
                    )
                    break
                pending_horizontal.update(snapshot.horizontal_clipped)
                pending_horizontal.difference_update(text for text in snapshot.blocks
                                                     if text not in snapshot.horizontal_clipped)
                pending_unobserved.update(snapshot.unobserved_blocks)
                pending_unobserved.difference_update(snapshot.blocks)
                if expansion_matches:
                    old_body = expanding.blocks[0]
                    if not result.jd.endswith(old_body):
                        result.reason = 'expand_content_unconfirmed'
                        break
                    merged, contiguous = result.jd[:-len(old_body)] + snapshot.blocks[0], True
                    pending_horizontal.discard(old_body)
                    pending_unobserved.discard(old_body)
                    expanding = None
                else:
                    merged, contiguous = merge_jd(result.jd, snapshot.blocks)
                if not contiguous:
                    result.reason = "scroll_gap"
                    break
                unchanged = merged == result.jd
                result.jd = merged
                start_seen = start_seen or (snapshot.start and snapshot.head_visible and not result.scrolls)
                if snapshot.blocked:
                    if (len(snapshot.blocks) != 1 or not snapshot.blocks[0].endswith('查看更多')
                            or not hasattr(self.adb, 'expand_job_description')):
                        result.reason = 'body_collapsed'
                        break
                    if any(event['ok'] for event in result.expansions):
                        result.reason = 'expand_not_confirmed'
                        break
                    remaining = deadline - time.monotonic()
                    if remaining < 5.5:
                        raise UiTimeoutError('展开正文等待预算不足')
                    expand_title = snapshot.raw_title or key[0]
                    event = self.workflow._adb_call('expand_job_description', expand_title, snapshot.blocks[0],
                                                    timeout=min(10, remaining))
                    result.expansions.append(event)
                    if event['ok']:
                        expanding = snapshot
                        continue
                    if event['reason'] != 'not_visible':
                        result.reason = event['reason']
                        break
                    if result.scrolls >= max_scrolls:
                        result.reason = 'scroll_limit'
                        break
                    if not snapshot.scrollable or snapshot.viewport is None:
                        result.reason = 'scroll_container_unknown'
                        break
                    self._swipe(snapshot.viewport, deadline)
                    result.scrolls += 1
                    continue
                if any(text.rstrip().endswith(("…", "...")) for text in snapshot.blocks):
                    result.reason = "truncated_content_unconfirmed"
                    break
                if snapshot.missing and result.jd:
                    result.reason = "conflicting_body_state"
                    break
                if snapshot.missing and not result.jd and not snapshot.clipped:
                    result.status, result.reason = ReadStatus.MISSING, "explicit_missing_body"
                    break
                if snapshot.end and (pending_horizontal or pending_unobserved
                                     or (snapshot.blocks and not snapshot.tail_visible)):
                    result.reason = "clipped_content_unconfirmed"
                    break
                if snapshot.end and result.scrolls and not snapshot.blocks:
                    result.reason = "body_tail_unconfirmed"
                    break
                if snapshot.end and start_seen and snapshot.tail_visible:
                    if result.jd:
                        result.status, result.reason = ReadStatus.COMPLETE, "body_boundaries_observed"
                    else:
                        result.reason = "empty_body_unconfirmed"
                    break
                if snapshot.end and not result.jd:
                    result.reason = "empty_body_unconfirmed"
                    break
                moved = previous_snapshot is not None and snapshot.body_bounds != previous_snapshot["body_bounds"]
                spans_viewport = (snapshot.body_bounds and snapshot.viewport
                                  and min(bounds[1] for bounds in snapshot.body_bounds) <= snapshot.viewport[1]
                                  and max(bounds[3] for bounds in snapshot.body_bounds) >= snapshot.viewport[3])
                if unchanged and result.scrolls and not moved and not spans_viewport:
                    result.reason = "scroll_stalled"
                    break
                if result.scrolls >= max_scrolls:
                    result.reason = "scroll_limit"
                    break
                if not snapshot.scrollable or snapshot.viewport is None:
                    result.reason = "scroll_container_unknown"
                    break
                self._swipe(snapshot.viewport, deadline)
                result.scrolls += 1
        except InterruptedError:
            stopped = True
            result.reason = "stopped"
        except (AdbTimeoutError, UiTimeoutError):
            result.reason = 'expand_not_confirmed' if expanding is not None else 'timeout'
        except (OSError, RuntimeError) as exc:
            result.status, result.reason = ReadStatus.FAILED, f"{type(exc).__name__}: {exc}"
        finally:
            # Do not issue Back after Stop, an identity failure, or on an unknown
            # page. A return failure does not turn a complete read into success.
            if return_to_list and not stopped and last is not None and result.snapshots and result.reason not in (
                    "identity_mismatch", "identity_unconfirmed", "window_changed", "metadata_changed",
                    "expand_identity_unconfirmed", "expand_content_unconfirmed"):
                self._return_to_list(key, result)
            elif return_to_list:
                result.return_status = "skipped"
            result.elapsed_s = time.monotonic() - started
        return result

    @staticmethod
    def _expanded_matches(before, after, key):
        if (after.identity_ambiguous or not title_matches(after.title, key[0])
                or before.window_id != after.window_id or len(before.blocks) != 1 or len(after.blocks) != 1
                or after.blocked):
            return False
        prefix = re.sub(r'(?:\.{3}|…+)\s*查看更多$', '', before.blocks[0]).rstrip()
        if prefix == before.blocks[0]:
            prefix = before.blocks[0][:-len('查看更多')].rstrip()
        return bool(prefix and after.blocks[0].startswith(prefix) and len(after.blocks[0]) > len(prefix))

    @staticmethod
    def _bound_to_job(snapshot, key, result):
        if snapshot.identity_ambiguous:
            return False
        if title_matches(snapshot.title, key[0]):
            return True
        # A scrolled viewport may hide the title; identical body on the same window retains binding.
        return bool(result.snapshots and not snapshot.title
                    and snapshot.blocks and snapshot.blocks == result.snapshots[-1]["blocks"]
                    and snapshot.window_id == result.snapshots[-1]["window_id"])

    def _swipe(self, viewport, deadline):
        self.adb.check_stop()
        # A uniform gesture can take up to its duration plus the transport's
        # existing five-second acknowledgement bound. Do not start it near expiry.
        if deadline - time.monotonic() < 5.5:
            raise UiTimeoutError("采集超时")
        left, top, right, bottom = viewport
        width, height = self.adb.size
        left, top, right, bottom = max(0, left), max(0, top), min(width, right), min(height, bottom)
        if right - left < 40 or bottom - top < 100:
            raise RuntimeError("正文滚动区域不足")
        x = left + (right - left) // 2
        start = top + (bottom - top) * 3 // 4
        end = top + (bottom - top) // 2
        # Keep substantial overlap and use the production uniform drag.
        self.workflow._adb_call("swipe", x, start, x, end, duration=500)

    def _return_to_list(self, key, result):
        try:
            self.adb.check_stop()
            deadline = time.monotonic() + self.workflow.timeout
            # Recheck identity immediately before Back; never recover blindly.
            snapshot = self._stable_snapshot(deadline)
            if (not self._bound_to_job(snapshot, key, result)
                    or snapshot.window_id != result.snapshots[-1]["window_id"]):
                result.return_status, result.return_reason = "skipped", "identity_unconfirmed"
                return
            self.workflow._adb_call("back")
            previous = None
            for root in self.workflow.ui_samples(deadline, step="return_list", dismiss_reminders=False):
                cards = self.workflow.job_list_cards(root)
                if cards is None:
                    continue
                state = job_list_state(root)
                if state.loading or state.retry:
                    previous = None
                    continue
                signature = (tuple((item["key"], item["bounds"]) for item in cards), state.token)
                if signature == previous and any(item["key"] == key for item in cards):
                    result.return_status = "complete"
                    return
                previous = signature
            result.return_status, result.return_reason = "unconfirmed", "list_not_confirmed"
        except InterruptedError:
            result.return_status, result.return_reason = "skipped", "stopped"
        except (OSError, RuntimeError) as exc:
            result.return_status, result.return_reason = "failed", str(exc)
