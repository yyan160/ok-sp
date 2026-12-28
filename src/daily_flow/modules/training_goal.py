"""读历练页「培养目标」列表，选出第一个能自动打的副本。只读列表、下翻和拨列表右上角的显示开关，不点「前往」，不改培养目标。

选出后仍由原流程从对应分类进入：核对名称、标价、直达按钮、战斗和领奖都不另写。"""
from dataclasses import dataclass, field
import re
from types import SimpleNamespace

import numpy as np

from src.daily_flow.reconnect import monotonic
from src.daily_flow.frame_gate import FrameGate, read_frame
from src.daily_flow.modules import training_return
from src.daily_flow.modules.training_catalog import category
from src.daily_flow.modules.training_options import GOAL, ONLY
from src.daily_flow.modules.training_run import TargetUnavailable, TrainingSkip, open_session, unique_hit
from src.daily_flow.modules.training_targets import EXERCISE, TARGETS
from src.daily_flow.modules.training_vision import _read
from src.daily_flow.template_match import Feature

RESULT = '培养目标'
TITLE = '培养还需获取资源'
TAB = '培养目标'
LIST = (590, 385, 1010, 866)
PRICES = (1370, 385, 1420, 866)  # 从花形图标右边读，避免把图标当作价格的百位
ONLY_LABEL = (1240, 298, 1572, 336)
ONLY_POINT = (1619, 316)
KNOB_OFF, KNOB_ON = 1600, 1638   # 圆点关在左、开在右
SCROLL_CAP = 8   # 最多往下翻几次
STEP, MAX_TICKS = 250, 16   # 一次往下挪多少像素（列表露出四百，一行一百四，前后总有一整行是重的），最多滚几格


class NoGoal(TrainingSkip):
    """已确认没有能按培养目标打的副本，或已在战斗、副本入口页：改用下拉框里的副本。没看清页面不算。"""


class ReturnFailed(TrainingSkip):
    """未确认退回，不能换目标或再按返回。"""


def can_retry(error, journal, receipt):
    return (isinstance(error, TargetUnavailable) and not journal.has_pending()
            and not any(r.entered or r.submitted for r in receipt.rounds))


@dataclass
class Selection:
    """一轮只选一次。只有确认不能直达且已退回，才从列表里另选。"""
    target: str | None = None
    skipped: list = field(default_factory=list)
    fallback: str | None = None

    def run(self, task, native, lease, journal, prepare, play):
        while self.fallback is None:
            if self.target is None:
                try:
                    self.target = choose(task, native, lease, journal, prepare, self.skipped)
                except NoGoal as error:
                    self.fallback = str(error)
                    return
            unavailable = play(self.target)
            if not unavailable:
                return
            if not leave(task, native, lease, journal, self.target):
                raise ReturnFailed(f'{self.target}：{unavailable}，且未确认回到大世界或主菜单，已停止')
            self.skipped.append(self.target)
            self.target = None


@dataclass(frozen=True)
class Goal:
    page: str = 'unknown'   # goal 培养目标列表 / other 历练页其他分类
    point: tuple | None = None
    rows: tuple = ()        # ((名称, y), ...)，只含同一行标价 30 的可打副本
    texts: tuple = ()       # 列表区全部文字与位置，用来判断是否翻到底
    only: bool | None = None  # 游戏里「仅显示当前危情等级所需材料」是否打开，看不清为 None


def _joined(task, frame, box):
    return ''.join(w.text.strip().replace(' ', '') for w in _read(task, frame, box))


def read_only(frame):
    """看圆点在左还是在右。两处必须一亮一暗，拨动途中或被遮挡时返回 None。"""
    def knob(x):
        return frame[ONLY_POINT[1]-7:ONLY_POINT[1]+8, x-7:x+8, :3].max(2)

    off, on = knob(KNOB_OFF), knob(KNOB_ON)
    bright, dark = (on, off) if on.mean() > off.mean() else (off, on)
    if np.percentile(bright, 5)-np.percentile(dark, 95) < 40:
        return None
    return bright is on


def read_goal(frame, task, hit):
    if not hit('training_heading', 560, 182, 784, 290, .90) or hit('training_notice', 878, 360, 1046, 476, .86):
        return Goal()
    if _joined(task, frame, (545, 298, 770, 336)) != TITLE:
        if _joined(task, frame, (296, 308, 406, 344)) == TAB:
            return Goal('other', (352, 326))
        return Goal()
    words = [(w.text.strip().replace(' ', ''), round(w.x*1920), round(w.y*1080)) for w in _read(task, frame, LIST)]
    prices = [round(w.y*1080) for w in _read(task, frame, PRICES) if w.text.strip() == '30']
    rows = tuple(sorted(((text, y) for text, x, y in words
                         if text in TARGETS and x < 800 and sum(abs(y-p) < 20 for p in prices) == 1),
                        key=lambda row: row[1]))
    texts = tuple((text, y) for text, x, y in words if len(re.findall('[\u4e00-\u9fff]', text)) > 2)  # 花纹会被读成字母
    only = read_only(frame) if '当前危情等级' in _joined(task, frame, ONLY_LABEL) else None
    return Goal('goal', None, rows, texts, only)


def _same(a, b):
    def key(goal):
        return goal.page, goal.only, [t for t, _ in goal.rows], [t for t, _ in goal.texts]
    return key(a) == key(b) and all(abs(p[1]-q[1]) <= 6 for p, q in zip(a.texts, b.texts))


def ticks(sent, before, after):
    """滚轮一格挪多少随分辨率变，4K 下只有二十像素。照上次滚的格数和几行字实际挪的距离，算下次滚几格。"""
    def rows(texts):
        names = [text for text, _ in texts]
        return {text: y for text, y in texts if names.count(text) == 1}
    before, after = rows(before), rows(after)
    moves = sorted(before[text]-after[text] for text in before.keys() & after.keys())
    if not moves or (move := moves[len(moves)//2]) <= 0:
        return sent
    return max(1, min(MAX_TICKS, round(STEP*sent/move)))


def _check(task):
    if task.config.get(GOAL) is not True:
        raise RuntimeError('「按培养目标选副本」已关闭，本轮停止')


def leave(task, native, lease, journal, target):
    """所选副本不能直达时退回大世界或主菜单，不追踪、不跑图。"""
    gateway = SimpleNamespace(journal=journal, expired=lambda: False)  # 返回自带 8 秒上限
    page = training_return.back(task, native, lease, gateway, target, keep_menu=True, settings=lambda: _check(task))
    return page in ('world', 'menu')


def choose(task, native, lease, journal, prepare, skipped=()):
    """回到历练页，读培养目标列表，返回副本名。没有可打的副本时抛 NoGoal，没看清时抛 TrainingSkip，都不消耗精力。

    skipped：本轮已确认不能直达的副本，不再选。"""
    def settings():
        _check(task)

    session = open_session(task, native, lease, target=EXERCISE, settings=settings, navigable=True)
    # leaving：站在上一个副本入口时按大世界处理，不操作该入口。
    pages = []

    def sample():
        view = session.sample(leaving=True)
        pages[:] = [view.page]
        return view

    prepare(task, native, lease, journal, sample, session.guard)
    if pages and pages[0] in ('battle', 'travel', 'difficulty', 'enter'):
        raise NoGoal('已在战斗或副本入口页')
    gate, features = FrameGate(), task.executor.feature_set

    def grab():
        session.guard()
        frame = read_frame(gate, task, native, session.guard)

        def hit(name, x, y, r, b, threshold=.90):
            return unique_hit(frame, features, Feature('sp_auto_'+name, (x/1920, y/1080, r/1920, b/1080)), threshold)
        return frame, hit

    def view():
        frame, hit = grab()
        return read_goal(frame, task, hit)

    def on_page():
        _, hit = grab()
        return bool(hit('training_heading', 560, 182, 784, 290, .90))

    def stable(pages):
        until, last = monotonic()+8, None
        while monotonic() < until:
            now = view()
            if not gate.resumed and now.page in pages and last is not None and _same(now, last):
                return now
            last = now
            task.sleep(.1)
        raise TrainingSkip('未读到培养目标列表')

    current = stable({'goal', 'other'})
    for _ in range(2):  # 点开标签；没设培养目标时点开也没有列表
        if current.page == 'goal':
            break
        native.click_client('training_goal', current.point, session.guard)
        task.sleep(1)
        current = stable({'goal', 'other'})
    if current.page != 'goal':
        raise NoGoal('「培养目标」里没有列表')
    want = task.config.get(ONLY) is True
    for _ in range(2):  # 只改列表显示哪些材料；点了没变再点一次
        if current.only in (want, None):
            break
        native.click_client('training_goal', ONLY_POINT, session.guard)
        task.sleep(.5)
        current = stable({'goal'})
    if current.only is not want:
        raise TrainingSkip(f'没能把游戏里的「{ONLY}」{"打开" if want else "关闭"}')
    seen, step = [], 2      # 先滚两格，看挪了多少
    for index in range(SCROLL_CAP+1):
        names = [text for text, _ in current.rows if text not in skipped]
        if names:
            name = names[0]
            task.info_set(RESULT, f'{category(name)} · {name}')
            return name
        seen += [text for text, _ in current.texts if text not in seen]
        if index == SCROLL_CAP or native.goal_scroll(session.guard, step, on_page) != step:
            break
        task.sleep(.6)
        after = stable({'goal'})
        if _same(after, current):
            break  # 已到底
        current, step = after, ticks(step, current.texts, after.texts)
    raise NoGoal('培养目标列表里没有能自动打的副本' + (
        f'（{"、".join(skipped)} 还不能快速移动，需先在游戏里走到一次）' if skipped
        else f'（读到：{"、".join(seen)[:80]}）' if seen else ''))
