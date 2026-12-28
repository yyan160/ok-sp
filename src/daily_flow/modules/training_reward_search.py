"""历练战后补找预算。同一场首次搜索与退回搜索共用；只计数和判断，不发输入。"""
from dataclasses import dataclass

# 合成测试取值，待实机校准（见任务交接）。
TURN_CAP = 24        # 同一场补找的实际转动总数（首次搜索与退回搜索合计）
RECOVER_CAP = 25     # 鼠标回中或边缘重试，单独计数，不算转动
SECONDS_CAP = 24.0   # 同一场补找累计用时
ROUND_CAP = 4        # 首次搜索加退回搜索的总轮数
STILL_CAP = 6        # 连续实际转动后，同侧屏边提示或标记位置仍不变
STILL_PX = 6
REREAD_SECONDS = 1.5  # 接近中转向后未连续确认指引时，单次原地重读时长（不发输入，计入累计用时）
REREAD_PX = 64        # 重读确认：相邻两帧标记横纵位移不超过此值（与接近流程的换边确认相同）


def side(page):
    """方向画面的左右；非方向画面返回 None。"""
    for name in ('left', 'right'):
        if page.startswith('reward_'+name):
            return name
    return None


def conflicting(a, b):
    """相邻两帧给出相反方向，不能据此转动。"""
    return None not in (side(a.page), side(b.page)) and side(a.page) != side(b.page)


def steady(a, b):
    """相邻两帧给出同一指引：页面相同；两帧都有标记时位移不超过 REREAD_PX。

    Scene 比较不含标记坐标，这里补上：跳到别处的同名标记不算连续确认。"""
    if a is None or b is None or a.page != b.page:
        return False
    if a.reward_marker is None or b.reward_marker is None:
        return True
    return max(abs(p-q) for p, q in zip(a.reward_marker, b.reward_marker)) <= REREAD_PX


@dataclass
class SearchBudget:
    turns: int = 0       # training_turn 返回 turned
    aimed: int = 0       # 接近流程中按标记方向的转动，另有原上限，仅供记录
    recovers: int = 0    # recentered / edge_retry
    stills: int = 0      # 连续整步转动后没有可核实的位移
    rounds: int = 0
    rereads: int = 0     # 接近中转向后原地重读的次数（不转动、不开新轮）
    spent: float = 0.
    reason: str = '尚未搜索'
    tail: tuple = ()     # 补找与重读中最近两帧的画面类型
    _last: tuple | None = None
    _base: int = 0
    _pending: tuple | None = None

    def open_round(self, reason):
        self.rounds += 1
        self.reason = reason
        return self.exhausted()

    def exhausted(self):
        if self.rounds > ROUND_CAP:
            return f'退回补找超过 {ROUND_CAP} 轮'
        if self.turns >= TURN_CAP:
            return f'实际转向达到 {TURN_CAP} 次'
        if self.recovers >= RECOVER_CAP:
            return f'鼠标回中或边缘重试达到 {RECOVER_CAP} 次'
        if self.spent >= SECONDS_CAP:
            return f'累计补找达到 {SECONDS_CAP:.0f} 秒'
        if self.stills >= STILL_CAP:
            return f'连续 {self.stills} 次转动后同侧提示或标记位置不变'
        return None

    def before_turn(self, view, divisor=1):
        """已确认、将要转动的画面。与上一次实际转动前比较，判断上次转动后画面是否不变。

        可重复调用：鼠标回中后再次调用不会重复累计。"""
        edge = view.page.endswith('_edge')
        point = view.reward_edge if edge else view.reward_marker
        self._pending = (view.page, point, divisor)
        if self._last is None:
            self.stills = 0
            return
        page, marker, step = self._last
        # 缩小转幅（除数 2–16）后提示不变是正常的，只有整步转动才计入「无变化」。
        still = False
        if page == view.page and step == divisor == 1:
            if point is not None and marker is not None:
                delta = max(abs(a-b) for a, b in zip(marker, point))
                # 同侧图标也会沿屏边移动。小幅抖动、跳到远处的异常点不算可靠进展。
                still = delta <= STILL_PX or (edge and delta > REREAD_PX)
            elif edge:
                still = True  # 缺少坐标时沿用原有同侧停手上限
        self.stills = self._base + 1 if still else 0

    def after_turn(self, outcome, *, aimed=False):
        if outcome == 'turned':
            self._last, self._base = self._pending, self.stills
            if aimed:
                self.aimed += 1
            else:
                self.turns += 1
        elif outcome in ('recentered', 'edge_retry'):
            self.recovers += 1  # 只移动了鼠标，不更新画面比较基准
        else:
            raise RuntimeError('补找转向未确认')
        self._pending = None

    def saw(self, page):
        self.tail = (*self.tail, page)[-2:]

    def summary(self, last_page):
        return (f'实际转向={self.turns}/{TURN_CAP}，对准转向={self.aimed}，'
                f'回中/边缘={self.recovers}/{RECOVER_CAP}，无变化={self.stills}/{STILL_CAP}，'
                f'轮次={self.rounds}/{ROUND_CAP}，重读={self.rereads}，用时={self.spent:.1f}/{SECONDS_CAP:.0f}秒，'
                f'末次原因={self.reason}，末帧={last_page}，末两帧={"/".join(self.tail) or "无"}')
