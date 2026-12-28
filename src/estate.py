"""城市地产只读流程。数值按界面从左到右对应，缺失不补零。"""
from dataclasses import dataclass

from src.daily import ESTATE, UNKNOWN, READY, TODO, DONE, Item, Observation

HOME, MENU, CITY = '主界面', '主菜单', '城中动向'
GUIDE = {HOME: '手动打开主菜单（Esc）', MENU: '选择左下「城中动向」', CITY: '选择左侧「地产」'}
EMPTY = (None, None)


def pair(values):
    return ' / '.join('?' if x is None else f'{x:,}' for x in values)


def clock(seconds):
    return f'{seconds // 60:02d}:{seconds % 60:02d}'


@dataclass(frozen=True)
class View:
    page: str = UNKNOWN
    amount: tuple = EMPTY
    rate: tuple = EMPTY
    balance: tuple = EMPTY
    available: bool = False
    cooldown: int | None = None
    milestone: tuple = EMPTY
    stage: int | None = None
    red: bool = False
    milestone_ready: bool | None = None

    @property
    def ready(self):
        return (self.available and self.cooldown is None and None not in self.amount + self.rate
                and any(self.amount) and any(self.rate))

    def report(self, note='', verified=False):
        if self.page == UNKNOWN:
            return Observation(note='切页、奖励动画或证据不足。' + note)
        if self.page in GUIDE:
            return Observation(self.page, (Item('下一步', GUIDE[self.page], '手动导航'),), '地产导航', note)
        cd = self.cooldown
        state = DONE if verified else TODO if cd is not None else READY if self.ready else UNKNOWN
        evidence = '冷却 ' + clock(cd) if cd is not None else '当前可领取' if self.ready else '待复核'
        rows = (Item('普通收益', pair(self.amount), evidence, state),
                Item('每分钟收益', pair(self.rate), '左右两栏分别计量', UNKNOWN if None in self.rate else '读数'),
                Item('右上余额', pair(self.balance), '按画面左右顺序', UNKNOWN if None in self.balance else '读数'),
                Item('里程碑奖励', pair(self.milestone) if self.milestone != EMPTY else '未读到预览',
                     '仅列两种余额对应项', UNKNOWN if self.milestone == EMPTY else '预览'),
                Item('计划阶段', str(self.stage) if self.stage is not None else '未知',
                     '有红点，领奖状态未知' if self.red else '领奖状态未知'))
        return Observation(self.page, rows, '地产专查', note or '单帧读数，未核验领取结果。')


def delta(before, after):
    if None in before.balance + after.balance:
        return EMPTY
    return tuple(b - a for a, b in zip(before.balance, after.balance))


def amount_stable(prev: View, view: View, elapsed: float) -> bool:
    """允许收益在两帧之间按每分钟速率单调自然增长；缺失、下降、零时长或超速率跳变仍视为未稳定。"""
    if prev.amount == view.amount:
        return True
    if (not 0 < elapsed <= 12 or prev.rate != view.rate
            or any(v is None or v < 0 for v in prev.amount + view.amount + view.rate)
            or not any(view.rate)):
        return False
    window = elapsed + min(elapsed * .75, 1.5)
    return all(0 <= b - a <= (int((rate * window + 1e-9) // 60) + 1 if rate > 0 else 0)
               for a, b, rate in zip(prev.amount, view.amount, view.rate))


class EstateSession:
    """只保留本轮同一次进入地产后的稳定读数。动画帧不得成为基线。"""
    def __init__(self):
        self.last = self.before = None
        self.since = self.last_time = None
        self.milestone = ''
        self.receipt = ''
        self.verified = False

    def feed(self, view, now, *, real_now=None, track_ready=True):
        prev = self.last
        if view.page in GUIDE or (not self.verified and self.since is not None and now - self.since > 12):
            self.before = self.since = None
            self.milestone = ''
            self.receipt = ''
            self.verified = False
        self.last = view
        # 保留领取前基线的时限随任务暂停，游戏里的冷却照常递减。
        real_now = now if real_now is None else real_now
        elapsed = real_now - self.last_time if self.last_time is not None else 0
        self.last_time = real_now
        if view.page == UNKNOWN or prev is None or view.page != prev.page:
            return Observation(note='等待页面稳定。')
        if view.page in GUIDE:
            return view.report()
        if (prev.rate, prev.balance, prev.available, prev.milestone, prev.stage, prev.red,
                prev.milestone_ready) != (view.rate, view.balance, view.available,
                                         view.milestone, view.stage, view.red, view.milestone_ready):
            return Observation(note='金额或面板变化中，等待复读。')
        cd = view.cooldown
        if (prev.cooldown is None) != (cd is None) or (cd is not None and
                not 0 <= prev.cooldown - cd <= elapsed + 1.5):
            return Observation(note='等待冷却读数稳定。')
        if prev.ready != view.ready or not amount_stable(prev, view, elapsed):
            return Observation(note='金额或面板变化中，等待复读。')
        old = self.before
        if track_ready and view.ready and None not in view.balance:
            if old and old.balance != view.balance:
                change = delta(old, view)
                if (change == old.milestone and any(change) and old.amount == view.amount
                        and old.milestone != view.milestone):
                    self.milestone = '里程碑余额增量 ' + pair(change) + '，与预览相符。'
                else:
                    self.milestone = '余额另有变化，已重建普通收益基线。'
            self.before, self.since = view, now
            self.receipt, self.verified = '', False
        elif old and cd is not None and not self.verified:
            diff = delta(old, view)
            if (view.amount == (0, 0) and diff == old.amount and view.rate == old.rate
                    and old.stage == view.stage and cd > 0):
                self.verified = True
                self.receipt = (f'普通收益 {pair(old.amount)} 清零，余额 {pair(old.balance)} → '
                                f'{pair(view.balance)}，增量与收益一致，进入冷却。')
            else:
                self.receipt = '普通收益未核实，金额、余额增量或冷却证据不全或冲突。'
        elif cd is not None and not self.receipt:
            self.receipt = '只看到冷却，缺少领取前基线。'
        if self.verified and (cd is None or view.amount != (0, 0) or not old or delta(old, view) != old.amount):
            self.verified = False
            self.receipt = '读数已变，请重新复核。'
        note = self.milestone + self.receipt
        if not note:
            note = '已稳定，请停留至核验结束。' if self.before else '当前证据不足，未建立领取前基线。'
        return view.report(note, self.verified)
