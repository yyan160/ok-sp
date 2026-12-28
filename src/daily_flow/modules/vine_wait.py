"""红藤牌桌与商店的画面等待，不发送输入。"""
from time import monotonic
from typing import NamedTuple


PHASES = {'table': '牌桌已出现', 'count': '手牌数量未确认', 'counters': '剩余次数未确认',
          'second_frame': '等待第二帧确认', 'transition': '过场'}
HAND_PHASES = ('count', 'counters', 'second_frame')
VINE_WAIT_SECONDS = 18
SECOND_FRAME_SECONDS = 2.0
REDEAL_DEADLINE = VINE_WAIT_SECONDS + SECOND_FRAME_SECONDS
TABLE_WAIT = 30
# 知情者满五个时，一手的计分演出实测有 31 秒；只等不点，最多等到 90 秒。
SHOW_LIMIT = 90
# 计分完，剩下的手牌先抬回来，再发新牌或播「竞秘成功」。实测从手牌露头到胜利页认出来要 5.5 秒。
SETTLE_SECONDS = 12.0


def shop_frames(task, sample, seconds=12, interval=.2, *, since=None):
    """入口检查新帧。重连或取帧中断后，这一笔只等回执，不再判定没点上。"""
    now = monotonic()
    previous = now if since is None else since
    deadline = now + seconds
    first = None
    continuous = True
    for _ in range(round(seconds / interval)):
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        task.sleep(min(interval, remaining))
        started = monotonic()
        frame, hit = sample()
        now = monotonic()
        if frame is None:
            deadline += now - started  # 重连期间不占用等回执的时间。
        # OK 取帧失败后会等一秒再取。两张画面隔了这么久就不能证明期间没变化。
        if frame is None or now - previous >= 1:
            continuous = False
        if first is None:
            first = now
        yield frame, hit, continuous and now - first >= 2.5
        previous = monotonic()  # 认这张画面花的时间不算间隔：货架上有四件货时，认一张要 1.6 秒


class Decision(NamedTuple):
    """没有停止原因也不用等待时，交回原流程继续核对。"""
    delay: float = 0
    stop: str = ''
    status: str = ''
    detail: str = ''


class HandWait:
    def __init__(self, state, player, reread_limit):
        self.counter = 'plays' if state['action'] == 'play' else 'discards'
        self.before = state[self.counter]
        self.ends_round = state.get('ends_round', False)
        self.receipt_base = getattr(player, 'receipts', 0)
        self.reread_limit = reread_limit
        self.wait = self.next_log = VINE_WAIT_SECONDS
        if self.ends_round:
            self.wait = SHOW_LIMIT
        self.phase = self.candidate = self.since = None
        self.reviews = 0
        self.evidence = False
        self.logged = set()

    def resume(self):
        # 遮挡后重新等第二帧，不清掉已见的证据和复核次数。
        self.since = None

    def late_stop(self, elapsed, state):
        """新手牌、胜利页和点击前复核共用同一期限，迟到的有效帧也不接受。"""
        limit = max(self.wait, REDEAL_DEADLINE)
        if elapsed >= limit:
            if self.ends_round:
                return self._timeout(None, '等待回合结算', elapsed)
            phase = PHASES[self.phase or 'transition']
            return (f'新手牌确认超过提交后 {limit:.0f} 秒（{phase}，复核 {self.reviews} 次），'
                    f'未接受迟到画面，停止操作')
        return ''

    def _hand(self, elapsed, state, player, waiting):
        late = self.late_stop(elapsed, state)
        if late:
            return Decision(stop=late)
        # 次数可能先扣，旧选牌和提交按钮仍在。还要等 Player 核实两张独立新帧。
        counted = state.get(self.counter) == self.before - 1
        receipted = getattr(player, 'receipts', 0) > self.receipt_base
        point = state.get('click')
        if counted and receipted and (point is None or point[1] != 692):
            action = '出牌' if self.counter == 'plays' else '弃牌'
            return Decision(status=f'新手牌已确认（{action}回执），恢复正常决策')
        self.wait = min(self.wait, TABLE_WAIT)
        if elapsed > self.wait:
            return Decision(stop=self._hand_stop(counted))
        return Decision(.08, status='' if waiting else '上一手待确认，等待结算与新手牌恢复，期间不点击')

    @staticmethod
    def _hand_stop(counted):
        if counted:
            return '次数已减少，但新手牌未恢复，停止操作'
        return '未确认出牌或弃牌次数减少，停止操作'

    def _observe(self, now, elapsed, state, player):
        from src.daily_flow.modules.vine import COUNTER_REASON
        phase = 'counters' if state.get('reason') == COUNTER_REASON else getattr(player, 'wait_phase', None)
        if phase not in PHASES:
            phase = None
        candidate = getattr(player, 'candidates', None)
        if phase == 'second_frame' and (self.since is None or candidate != self.candidate):
            self.since, self.candidate = now, candidate
        if phase in ('counters', 'second_frame'):
            self.evidence = True
        # 只在 18～20 秒间、从未见过新手牌证据时延长一次。弃牌没有计分演出。
        if not self.evidence and self.wait == VINE_WAIT_SECONDS and VINE_WAIT_SECONDS <= elapsed < REDEAL_DEADLINE:
            self.wait = SHOW_LIMIT if self.counter == 'plays' else TABLE_WAIT
        if self.wait == SHOW_LIMIT and (phase not in (None, 'transition') or state.get('reason')
                                        or state.get('gap') or state.get('missing')):
            # 演出后才见到牌桌，剩牌抬回来的留 12 秒等发牌或胜利页，新手牌只差核对的留 2 秒。之后都不续期。
            settle = SECOND_FRAME_SECONDS if phase in ('counters', 'second_frame') else SETTLE_SECONDS
            self.wait = min(SHOW_LIMIT, max(TABLE_WAIT, elapsed + settle))
        if phase == 'counters' and elapsed < self.wait and self.reviews < self.reread_limit:
            self.reviews += 1  # 只供下一帧复核按钮数字，不消耗整帧重读次数。
        return phase

    def _status(self, phase, stage, elapsed):
        if phase in HAND_PHASES:
            self.phase = phase
            if phase not in self.logged:
                self.logged.add(phase)
                return f'上一手待确认，等待新手牌：{PHASES[phase]}，复核 {self.reviews} 次，期间不点击'
        else:
            reminder = stage == '等待演出' and self.wait == SHOW_LIMIT and self.next_log <= elapsed < self.wait
            if reminder or stage not in self.logged:
                self.logged.add(stage)
                if reminder:
                    self.next_log = elapsed + 15
                status = '计分演出还没完' if reminder else f'上一手待确认，{stage}'
                return f'{status}，已等 {elapsed:.0f} 秒，期间不点击'
        return ''

    def _timeout(self, phase, stage, elapsed):
        if phase in ('count', 'second_frame'):
            late = '超时' if phase == 'second_frame' else ''
            return f'出牌或弃牌后{PHASES[phase]}{late}，复核 {self.reviews} 次，停止操作'
        if self.wait > VINE_WAIT_SECONDS:
            return f'出牌或弃牌后画面未恢复（{stage}，已等 {elapsed:.0f} 秒，复核 {self.reviews} 次），停止操作'
        return f'出牌或弃牌后画面未恢复（过场，复核 {self.reviews} 次），停止操作'

    def step(self, now, elapsed, state, player, waiting, win_stage):
        """elapsed 扣除了遮挡暂停。只在出牌后且没有新手牌读数时查看胜利横幅。"""
        page = state['page']
        if page in ('round_win', 'win_settle'):
            return Decision(stop=self.late_stop(elapsed, state))
        if self.ends_round and page in ('hand', 'unknown', 'transition'):
            late = self.late_stop(elapsed, state)
            if late:
                return Decision(stop=late)
            return Decision(.20, status='' if waiting else '已提交最后一手，等待回合结算，期间不点击')
        if page == 'hand':
            return self._hand(elapsed, state, player, waiting)
        if page not in ('unknown', 'transition'):
            return Decision()
        phase = self._observe(now, elapsed, state, player)
        stage = win_stage() if self.counter == 'plays' and phase not in HAND_PHASES else '等待演出'
        status = self._status(phase, stage, elapsed)
        confirming = (phase == 'second_frame' and now-self.since < SECOND_FRAME_SECONDS
                      and elapsed < REDEAL_DEADLINE)
        if elapsed < self.wait or confirming:
            if not status and not waiting:
                status = '上一手待确认，等待牌局动画结束，期间不点击'
            return Decision(.20, status=status)
        if state.get('reason'):
            # 整帧重读与普通选牌共用，交回外层按原次数复核。
            detail = f'（{PHASES[phase]}，等待中复核 {self.reviews} 次）' if phase else ''
            return Decision(status=status, detail=detail)
        return Decision(stop=self._timeout(phase, stage, elapsed), status=status)
