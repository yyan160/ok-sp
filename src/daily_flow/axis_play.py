"""程序打：一帧一帧决定现在该做轴里的哪一下。只作判断；按键由战斗循环发送，化解和闪避永远排在前面。"""
from dataclasses import dataclass

from src.daily_flow.axis import KINDS, SWITCH_APART, Track, describe
from src.daily_flow.axis_advice import OTHER, USES

PRESS_GAP = .45     # 技能没反应时隔这么久再按
SWITCH_GAP = .25    # 切人没反应时隔这么久再按；切成的话，轮盘 0.15 秒内就会变
SWITCH_WAIT = 4.    # 一直切不过去，满这么久就跳过这个人。大招演出后还有收势，灰姑娘约 3 秒内切不了人
ABSENT = 20.        # 切不过去的人，这么久以内不再试（多半已倒下）
BLIND = 1.5         # 按了切人却一直看不清轮盘，这么久后当作已经切成
LANDED = .15        # 刚切上来时图标可能还是上一个人的，等这么久再看、再按
SETTLE = .3         # 按下后先停手这么久，别让普攻把它顶掉
JOINED = .15        # 后面一步是合轴：只停这么久就接着按
TRIES = 2           # 技能按过还亮着，最多按这么多次；放完仍亮、多按会出别的招的只按一次（USES 里的 once）
PAUSE = .25         # 化解和闪避时游戏变慢，也不来问该打什么；两次问之间最多算这么久，免得爆发里的技能还没好就跳过
CUTSCENE = 1.       # 隔这么久才来问：中间是大招演出或玩家在打，不算在这一步的时间里
LIT_WAIT = 12.      # 必须放的技能，最多边打边等这么久
SKIP_DARK = .25     # 选了「没亮就跳过」的，连续暗这么久就跳过
RECOVER = 1.        # 刚开打，或刚应付完化解、闪避、演出，两个图标可能都还灰着：先打这么久再决定跳过
STRAY = .6          # 在场的一直不是该在场的人，满这么久就重新切一次


@dataclass
class Seen:
    """一帧战斗画面里轴要用到的东西。"""
    slot: int | None = None
    skill: bool = False
    skill_dark: bool = False
    ultimate: bool = False
    ultimate_dark: bool = False
    full: bool = False


class Play:
    """next() 返回 'attack' 普攻、'charge' 按住左键、'hold_skill' 按住技能、'idle' 松手，
    或要按一下的键：'1'～'4'、'e'、'q'、'shift'。"""

    def __init__(self, axis, track=None):
        self.axis, self.track = axis, track or Track(axis)
        self.absent = {}
        self.notes = []       # 没做成的步骤，供显示和日志
        self.last = self.slot = None
        self.here = 0.        # 现在在场的人已经上场多久
        self.switched = -1e9  # 上一次切成是什么时候按的
        self.dark = {'skill': 0., 'ultimate': 0.}  # 两个图标各自连续暗了多久
        self.calm = 0.        # 上一次被打断后打了多久
        self.fresh()

    def fresh(self, spent=0.):
        """当前这步重新开始。玩家打过一阵、程序再接手时也调用，spent 是这一步已经打了多久。"""
        self.spent = spent
        self.pressed = None   # 最近一次为这一步按键的时刻
        self.tries = 0
        self.stray = 0.
        self.away = False     # 按完后画面消失过一阵

    def _note(self, text):
        self.notes.append(text)
        del self.notes[:-20]

    def _go(self, to):
        self.track.n = to
        self.fresh()

    def _look(self, seen, gap):
        away = gap >= CUTSCENE
        if away:
            gap, self.away = 0., self.pressed is not None
        self.spent += min(gap, PAUSE)
        self.calm = 0. if away or gap > PAUSE else self.calm+gap
        changed = seen.slot is not None and seen.slot != self.slot
        for kind, dark in (('skill', seen.skill_dark), ('ultimate', seen.ultimate_dark)):
            self.dark[kind] = self.dark[kind]+gap if dark and not away and not changed else 0.
        self.here = 0. if changed else self.here+gap
        self.slot = seen.slot if changed else self.slot
        if self.track.step.kind == 'switch' or seen.slot in (None, self.axis.slot(self.track.n)):
            self.stray = 0.
        else:
            self.stray += gap
            if self.stray >= STRAY:
                self._go(self.axis.entry(self.track.n))

    def next(self, seen, now):
        gap = now - self.last if self.last is not None else 0.
        self.last = now
        if len(self.axis.team) == 1:
            seen.slot = 1
        self._look(seen, gap)
        for _ in range(len(self.axis.steps)+1):
            step = self.track.step
            move = self._switch(step, seen, now) if step.kind == 'switch' else self._act(step, seen, now)
            if move is not None:
                return move
            self._go(self.track.n+1)
        return 'attack'

    def _switch(self, step, seen, now):
        """返回 None 表示这一步做完了，下同。"""
        if seen.slot == step.slot:
            self.absent.pop(step.slot, None)
            self.switched = self.switched if self.pressed is None else self.pressed
            return None
        if self.away:  # 按完正好进了大招演出：从演出结束重新算
            self.spent, self.away = 0., False
        if self.absent.get(step.slot, 0) > now or self.pressed is not None and self.spent >= SWITCH_WAIT:
            if self.pressed is not None:
                self.absent[step.slot] = now+ABSENT
                self._note(f'没能{describe(step, self.axis.team)}，先跳过')
            # 停在下一次切人的前一步，由 next 接着往后走
            self._go(next(i for i in self.track.ahead() if self.axis.at(i).kind == 'switch')-1)
            return None
        if self.pressed is not None:
            waited = now-self.pressed
            if seen.slot is None and self.spent >= BLIND:
                return None
            if waited < JOINED:
                return 'idle'
            if waited < SWITCH_GAP or seen.slot is None:
                return 'attack'
        elif now-self.switched < SWITCH_APART+.02:
            return 'idle'
        self.pressed = now
        return str(step.slot)

    def _act(self, step, seen, now):
        info = KINDS[step.kind]
        if not info.lit:
            if step.kind == 'dodge':
                if self.pressed is None:
                    self.pressed = now
                    return 'shift'
                return 'idle' if now-self.pressed < (JOINED if self._hurry() else SETTLE) else None
            if self.spent >= step.seconds or step.kind == 'gauge' and seen.full:
                return None
            return {'wait': 'idle', 'charge': 'charge'}.get(step.kind, 'attack')
        kind = 'ultimate' if step.kind == 'ultimate' else 'skill'
        lit = getattr(seen, kind)
        once = kind in USES.get(self.axis.team[self.axis.slot(self.track.n)-1], OTHER).once
        if self.pressed is not None:
            waited = now-self.pressed
            if step.kind == 'hold_skill':
                return 'hold_skill' if self.spent < step.seconds else None
            if self.away or waited >= JOINED and self._hurry() or waited >= SETTLE and (once or not lit):
                return None
            if waited < PRESS_GAP:
                return 'idle' if waited < SETTLE else 'attack'
            if self.tries >= TRIES:
                return None
        elif self.here < LANDED:
            return 'idle'
        elif not lit:
            if step.optional and self.dark[kind] >= SKIP_DARK and self.calm >= RECOVER:
                return None
            if self.spent >= LIT_WAIT:
                self._note(f'{describe(step)}一直没亮，跳过')
                return None
            return 'attack'
        self.pressed, self.tries = now, self.tries+1
        if step.kind == 'hold_skill':
            self.spent = 0.
            return 'hold_skill'
        return info.key

    def _hurry(self):
        return self.axis.at(self.track.n+1).joined
