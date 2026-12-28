"""打轴提醒走到第几步：玩家按对键就往前走，画面只用来核对。纯判断，不看窗口，不发送输入。

按错键时箭头不动；真的打到了别处（跳过几步，或换成了别的人并一直打着），箭头才跟过去，并记下漏掉的那步。"""
from collections import deque
from dataclasses import dataclass

from src.daily_flow.axis import COMBO, DEFENCE, KINDS, SWITCH_APART, Track, describe

REFUSED = .45     # 按了切人，还是原来那个人在场满这么久：这一下游戏没认（切成的话 0.15 秒内就会变）
UNSWITCHED = 1.   # 换成了别的人，满这么久才跟过去
DARK = .6         # 图标是暗的：读数在这么久以内才作准
SKIP_DARK = .4    # 选了「没亮就跳过」的，连续暗这么久就跳过
ENOUGH = .6       # 长按到要求的这个比例就松手，也算做完
BLIND = 2.5       # 战斗画面里这么久看不清轮盘，就停下提醒并说明原因
RUNNING = ('attack', 'gauge', 'wait')  # 只看时间的步骤：和程序换手时接着算，不从头来


@dataclass(frozen=True)
class Slip:
    """玩家刚出的一个错，供提示条显示。"""
    time: float
    words: str
    missed: int | None = None  # 漏掉的最后一步；None 表示按错了键


class Follow:
    def __init__(self, axis, track=None):
        self.axis, self.track = axis, track or Track(axis)
        self.has_finish = any(step.kind == 'finish' for step in axis.steps)
        self.switched = -1e9   # 上一次切人是什么时候按的
        self.opener = None     # 开打时在场的人
        self.hits = 0
        self.lit = {}          # 'skill' / 'ultimate' -> (时刻, True 亮 / False 暗 / None 不确定)
        self.fresh()

    def fresh(self):
        """从当前这步重新开始看。"""
        self.held = set()
        self.paused = None
        self.recent = deque(maxlen=12)  # 最近按过的切人和技能键：(键, 时刻)
        self.began = None      # 当前这步从什么时候开始计时
        self.slot = None       # 画面上正在场的人
        self.wrong = None      # 从什么时候起在场的不是该在场的人
        self.blind = None      # 从什么时候起看不清轮盘
        self.dark_since = {}
        self.shown = {}        # 在场那个人的两个图标，不管轮没轮到他：亮没亮、什么时候看的
        self.slip = None

    def take(self, play, used, now):
        """程序让开，改为跟着玩家走。used：这一步的键程序刚按出去，算做过了。"""
        self.fresh()
        self.hits = play.hits
        if used or self.step.taps and self.hits >= self.step.taps:  # 次数已打满，只差时间没到，也算做完
            self._done(now)
        elif self.step.kind in RUNNING:
            self.began = now-play.spent

    def give(self, now):
        """程序要接着打。在场的不是该在场的人时，马上跟到他那里，不再等。返回这一步已经打了多久。"""
        if self.wrong is not None and (self._asked() or now-self.wrong >= REFUSED):
            self._catch_up(now)
        if self.step is None:
            return 0.
        if self.step.taps:
            return self.hits*self.step.seconds/self.step.taps
        return now-self.began if self.began is not None and self.step.kind in RUNNING else 0.

    @property
    def step(self):
        return self.track.step

    @staticmethod
    def key(step):
        return step.key

    def _go(self, to, now):
        self.track.go(to, self.hits)
        self.hits = 0
        self.paused = None
        self.wrong = None
        step = self.step
        if step is None:
            self.began = self.slip = None
            return
        # 上一步一直按着左键没松，这一步也是左键：从现在开始算
        going = step.kind == 'wait' or bool(step.seconds) and self.key(step) == 'lmb' and 'lmb' in self.held
        self.began = now if going else None
        if step.kind == 'release' and 'lmb' not in self.held:
            self._done(now)     # 松早了一点。已经松开，不再等他松第二次

    def _done(self, now):
        if self.step.switches:
            self.lit.clear()  # 刚才看到的是上一个人的图标
        self._go(self.track.n+1, now)

    def _jump(self, to, now):
        """玩家直接打到了后面：中间该做没做的记下来，箭头跟过去。"""
        missed = [i for i in range(self.track.n, to) if not (
            self.axis.at(i).optional or self.axis.at(i).kind == 'wait' or i == self.track.n and self.began is not None)]
        if missed:
            self.slip = Slip(now, f'漏了 {len(missed)} 步' if len(missed) > 1 else
                             f'漏了「{describe(self.axis.at(missed[0]), self.axis.team)}」', missed[-1])
        self._go(to, now)

    def dark(self, kind, now, icons=None):
        """图标刚看过、确定没亮。"""
        seen = (self.lit if icons is None else icons).get('skill' if kind == 'hold_skill' else kind)
        return bool(seen and seen[1] is False and now - seen[0] <= DARK)

    def press(self, key, now):
        if key == KINDS['finish'].key and not self.has_finish:
            return
        self.tick(now)  # 前面按时间走的步骤可能已经到点，只是下一张画面还没来
        step = self.step
        if step is None:
            return
        self.held.add(key)
        if key in DEFENCE and key != step.key:
            if self.paused is None and (step.kind in COMBO or step.kind == 'wait'):
                self.paused = now
            return
        kind = {'e': 'skill', 'q': 'ultimate'}.get(key)
        # 玩家切上来的这个人技能还没亮，按了没用，不用记
        if key not in ('shift', 'lmb') and not (kind and self._asked() and self.dark(kind, now, self.shown)):
            self.recent.append((key, now))
        if step.kind == 'release' and key == 'lmb':
            return
        if key == self.key(step):
            if KINDS[step.kind].lit and self.dark(step.kind, now):
                self.slip = Slip(now, f'{KINDS[step.kind].name}还没好')
            elif step.switches and now-self.switched < SWITCH_APART-.02:
                self.slip = Slip(now, f'切得太快，游戏没认，再按一次 {key}')
            else:
                if self.slip is not None and self.slip.missed is None:
                    self.slip = None  # 按对了，刚才的错就不用再标红
                if step.seconds:
                    self.began = now if self.began is None else self.began
                else:
                    self.switched = now if step.switches else self.switched
                    self._done(now)
        elif key != 'lmb':  # 普攻随时能按，不算错
            to = self._later(key)
            if to is None:
                if not self._spare(key):
                    self.slip = Slip(now, '按错了，' + self._wanted())
            elif self.dark(self.axis.at(to).kind, now):
                self.slip = Slip(now, f'{KINDS[self.axis.at(to).kind].name}还没好')
            else:
                self._jump(to, now)
                self.press(key, now)

    def _later(self, key):
        """这个键是后面哪一步的：同一个人后面的技能，或下一个该上场的人。再远的先当按错。"""
        if not self.step.switches:
            for i in self.track.ahead():
                if self.key(self.axis.at(i)) == key:
                    return i
                if self.axis.at(i).switches:
                    break
        return None

    def _spare(self, key):
        """在场这个人刚才「没亮就跳过」的技能，后来亮了又补按；或怕没切成，又按了一次切人：不算错。"""
        for i in range(self.track.n-1, -1, -1):
            step = self.axis.at(i)
            if self.key(step) == key and (step.optional or step.switches):
                return True
            if step.switches:
                break
        return False

    def _wanted(self):
        step = self.step
        if step.kind == 'wait':
            return '先等一下'
        if step.kind in ('hold', 'release'):
            return '该'+describe(step)
        return f'该{describe(step, self.axis.team)}' if step.switches else f'该按{KINDS[step.kind].name}'

    def release(self, key, now):
        held = key in self.held
        self.held.discard(key)
        if self.paused is not None:
            if not self.held.isdisjoint(DEFENCE):
                return
            to = self.track.restart(self.hits)
            if to is not None:
                self._go(to, now)
            elif self.began is not None:
                self.began += now-self.paused
            self.paused = None
            return
        self.tick(now)
        step = self.step
        if step is None:
            return
        if key == 'lmb' and held and step.kind == 'attack':
            self.hits += 1
            if self.hits == step.taps:
                self._done(now)
            return
        if key == 'lmb' and step.kind == 'release':
            self._done(now)
            return
        if key == self.key(step) and step.kind in ('hold_skill', 'charge') and self.began is not None:
            if now - self.began >= step.seconds*ENOUGH:
                self._done(now)
            else:
                self.began = None

    def away(self):
        """大招演出、转场等没有战斗界面的时候：不核对，回来后重新计时。"""
        self.slot = self.wrong = self.blind = None
        self.dark_since.clear()

    def icons(self, slot, skill, ultimate, now):
        """记下两个图标亮没亮。在场的不是这一步的人时，看到的是别人的图标，不算数。"""
        mine = slot == self.axis.slot(self.track.n)
        for kind, value in (('skill', skill), ('ultimate', ultimate)):
            self.shown[kind] = now, value
            value = value if mine else None
            self.lit[kind] = now, value
            if value is not False:
                self.dark_since.pop(kind, None)
            else:
                self.dark_since.setdefault(kind, now)

    def look(self, slot, now, *, skill=None, ultimate=None, full=False, finish=None):
        """一帧战斗画面：谁在场、技能和绝技亮没亮（True / False / None 不确定）、圆盘满没满。"""
        if self.step is None:
            return
        if slot != self.slot:
            self.slot, self.wrong = slot, None
            self.dark_since.clear()  # 换了人，图标也换了
        self.icons(slot, skill, ultimate, now)
        if finish is False and self.step.kind == 'finish':
            self.dark_since.setdefault('finish', now)
        else:
            self.dark_since.pop('finish', None)
        if slot is None:
            self.blind = now if self.blind is None else self.blind
            return
        self.blind = None
        self.opener = self.opener or slot
        step, before = self.step, self._before()
        if step.switches and slot == step.slot:
            self._done(now)
            return
        if slot != self.axis.slot(self.track.n):
            if step.switches and before == slot:
                self.wrong = None  # 还没切，正常等着
                return
            self.wrong = now if self.wrong is None else self.wrong
            if now - self.wrong >= (REFUSED if slot == before and not self._asked() else UNSWITCHED):
                self._catch_up(now)
            return
        self.wrong = None
        kind = 'skill' if step.kind == 'hold_skill' else step.kind
        if (step.optional and self.began is None and kind in self.dark_since
                and now - self.dark_since[kind] >= SKIP_DARK):
            self._done(now)
        elif step.kind == 'gauge' and full:
            self._done(now)

    def _before(self):
        """这一步的人上场之前，在场的是谁。"""
        entry = self.axis.entry(self.track.n)
        return self.axis.slot(entry-1) if entry else self.opener

    def _asked(self):
        """在场的这个人，是不是玩家最后一次按切人要的那个。"""
        return next((key for key, _ in reversed(self.recent) if key.isdigit()), '') == str(self.slot)

    def _catch_up(self, now):
        """在场的一直不是该在场的人。还是原来那个人：没切成，退回切人那步；换成了别人：跟到后面轮到他的地方。"""
        slot, before = self.slot, self._before()
        if self.step.switches or slot != before or self._asked():
            for i in self.track.ahead():
                if self.axis.at(i).switches and self.axis.at(i).slot == slot:
                    keys = list(self.recent)
                    since = next((time for key, time in reversed(keys) if key == str(slot)), self.wrong)
                    self._jump(i, now)
                    self._done(now)
                    for key, time in keys:  # 他上场以后已经放过的技能补记上
                        if key in ('e', 'q', KINDS['finish'].key) and time >= since:
                            self.press(key, time)
                    return
        self._go(self.axis.entry(self.track.n), now)
        self.slip = Slip(now, f'没切成，再按一次 {self.step.slot}' if slot == before else self._wanted())

    def unclear(self, now):
        """现在提醒不准的原因；看得清时为空。"""
        return '看不清左下角的队伍，先别照着按' if self.blind is not None and now-self.blind >= BLIND else ''

    def tick(self, now):
        """按时间走的步骤到点就往前。返回当前这步完成的比例。"""
        step = self.step
        if self.paused is not None or self.began is None or not step.seconds:
            return 0.
        if step.taps:
            return self.hits/step.taps
        share = (now-self.began)/step.seconds
        if share >= 1 and step.kind != 'gauge':
            self._done(now)
            return 0.
        return min(1., share)
