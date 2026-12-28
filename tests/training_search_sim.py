"""历练战后补找的合成轨迹。只用模拟时钟、替身画面与输入记录，不读截图、不连游戏。

方位以鼠标相对单位表示（正数在右），周长、可见范围与标记横坐标均为合成假设，
只用于比较同一组轨迹在修改前后的找到次数、转向次数、超时次数与误输入次数。

复跑（修改后）：python tests/training_search_sim.py
对照（修改前）：git show 196235a:src/daily_flow/modules/training_run.py > old_run.py
               python tests/training_search_sim.py old_run.py
"""
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import importlib.util
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.daily_flow.journal import ActionJournal

PERIOD = 6000            # 合成周长
IN_FRAME = 900           # 画内可见
EDGE = 1800              # 只露屏边箭头
STEP = {'left': 500, 'right': 500, 'left_small': 500, 'right_small': 500,
        'left_edge': 1500, 'right_edge': 1500, 'left_far': 1500, 'right_far': 1500}
DIRECTIONAL = ('reward_left', 'reward_right')
STOP_INPUT = {'unknown', 'battle', 'single', 'double', 'result'}


class Handoff(Exception):
    """已交给接近流程（首次 W/A/D/F）。轨迹在此结束，不进入领取。"""


@dataclass
class Trajectory:
    name: str
    bearing: int | None = None          # None：始终看不到
    vanish: int = 0                     # 每次实际转动后读不到的帧数
    vanish_turns: int | None = None     # 只在前 N 次转动后消失
    stuck: str | None = None            # 固定返回的画面（如同侧箭头不变）
    stuck_marker: tuple | None = None
    appear: tuple | None = None         # (第 N 次实际转动后, 方位)：此前一直看不到
    lose_after: int | None = None       # 第 N 次实际转动后奖励永久丢失
    script: list = field(default_factory=list)   # 前若干帧强制画面
    recenter_every: int = 0             # 每 N 次转动有一次鼠标回中
    event: tuple | None = None          # (第 N 次转动后, 'battle'|'single'|'revoke'|'pause')
    by_turn: list | None = None         # 按实际转动次数返回的画面 [(page, marker)]，超出用最后一项
    expect: str = 'found'               # found / stop


def _wrap(b):
    return (b + PERIOD//2) % PERIOD - PERIOD//2


class World:
    def __init__(self, tr, traj, task):
        self.tr, self.t, self.task = tr, traj, task
        self.b = traj.bearing
        self.turned = self.recentered = self.calls = 0
        self.hidden = 0
        self.lost = False
        self.samples = []
        self.inputs = []
        self.wrong = 0
        self.script = list(traj.script)
        self.event = None
        self.found = False

    # --- 画面 -----------------------------------------------------------
    def truth(self):
        tr = self.tr
        if self.t.by_turn:
            page, marker = self.t.by_turn[min(self.turned, len(self.t.by_turn) - 1)]
            return tr.Scene(page, reward_marker=marker)
        if self.t.stuck:
            return tr.Scene(self.t.stuck, reward_marker=self.t.stuck_marker)
        if self.b is None or self.lost:
            return tr.Scene('reward_world')
        b = _wrap(self.b)
        if abs(b) <= IN_FRAME:
            x = 960 + round(b*.75)
            dx = x-960
            marker = (x, 300)
            if abs(dx) <= 180:
                return tr.Scene('reward_walk', reward_marker=marker)
            side = 'right' if dx > 0 else 'left'
            return tr.Scene('reward_'+side+('_small' if abs(dx) < 340 else '_far'), reward_marker=marker)
        if abs(b) <= EDGE:
            return tr.Scene('reward_right_edge' if b > 0 else 'reward_left_edge')
        return tr.Scene('reward_world')

    def sample(self, reward):
        tr = self.tr
        if self.event:
            view = self.event
        elif self.script:
            view = self.script.pop(0)
        elif self.hidden:
            self.hidden -= 1
            view = tr.Scene('reward_world')
        else:
            view = self.truth()
        self.samples.append(view)
        return view

    # --- 输入 -----------------------------------------------------------
    def _judge(self, kind):
        last = self.samples[-1] if self.samples else self.tr.Scene()
        prev = self.samples[-2] if len(self.samples) > 1 else self.tr.Scene()
        wrong = last.page in STOP_INPUT
        if kind == 'turn':
            sides = {p.page.split('_')[1] for p in (last, prev) if p.page.startswith(DIRECTIONAL)}
            wrong = wrong or len(sides) > 1 or prev.page in STOP_INPUT
        else:
            truth = self.truth()
            wrong = wrong or not (truth.page in ('reward_walk', 'reward_adjacent', 'reward_prompt')
                                  or truth.page.endswith('_small'))
        self.wrong += wrong

    def turn(self, direction, guard, *, divisor=1):
        guard()
        self._judge('turn')
        self.inputs.append(f'{direction}:{divisor}')
        self.calls += 1
        every = self.t.recenter_every
        if every and self.calls % every == 0:
            self.recentered += 1
            return 'recentered'
        self.turned += 1
        if self.b is not None and not self.t.stuck:
            step = STEP[direction]//divisor
            self.b -= step if direction.startswith('right') else -step
        if self.t.appear and self.turned == self.t.appear[0]:
            self.b = self.t.appear[1]
        if self.t.vanish and (self.t.vanish_turns is None or self.turned <= self.t.vanish_turns):
            self.hidden = self.t.vanish
        if self.t.lose_after is not None and self.turned >= self.t.lose_after:
            self.lost = True
        if self.t.event and self.turned == self.t.event[0]:
            kind = self.t.event[1]
            if kind == 'revoke':
                self.task.config[self.tr.ALLOW] = False
            elif kind == 'pause':
                self.task.paused = True
            else:
                self.event = self.tr.Scene(kind)
        return 'turned'

    def keys(self, buttons, seconds, guard):
        guard()
        self._judge('key')
        self.inputs.append(buttons[0])
        self.found = True
        raise Handoff(buttons[0])

    def click(self, name, point, guard):
        guard()
        self.inputs.append(name)
        if name == 'training_enter':
            self.script = [self.tr.Scene('battle')]*2 + [s for s in self.script if s.page != 'enter']
            return
        self.wrong += 1  # 搜索阶段不应出现其他点击（含领奖确认）
        raise AssertionError(name)


TRAJECTORIES = [
    Trajectory('初始在右（画内）', 600),
    Trajectory('初始在左（画内）', -600),
    Trajectory('初始在右（屏边箭头）', 1200),
    Trajectory('初始在左（屏边箭头）', -1200),
    Trajectory('屏幕外偏右', 2400),
    Trajectory('屏幕外偏左', -2400),
    Trajectory('转向后短暂消失（右）', 1200, vanish=3, vanish_turns=2),
    Trajectory('转向后短暂消失（左）', -1200, vanish=3, vanish_turns=2),
    Trajectory('转向后较长消失（右）', 1200, vanish=12, vanish_turns=1),
    Trajectory('转向后较长消失（左）', -1200, vanish=12, vanish_turns=1),
    Trajectory('转动后标记原位不变（右）', stuck='reward_right_far', stuck_marker=(1500, 300), expect='stop'),
    Trajectory('转动后标记原位不变（左）', stuck='reward_left_far', stuck_marker=(420, 300), expect='stop'),
    Trajectory('同侧箭头持续不变（右）', stuck='reward_right_edge', expect='stop'),
    Trajectory('同侧箭头持续不变（左）', stuck='reward_left_edge', expect='stop'),
    Trajectory('首轮将尽后接近丢标（右）', appear=(20, 1200), lose_after=21, expect='stop'),
    Trajectory('首轮将尽后接近丢标（左）', appear=(20, -1200), lose_after=21, expect='stop'),
    Trajectory('首轮将尽后才出现（右）', appear=(20, 1200)),
    Trajectory('首轮将尽后才出现（左）', appear=(20, -1200)),
    Trajectory('鼠标回中穿插（右）', 2400, recenter_every=2),
    Trajectory('鼠标回中穿插（左）', -2400, recenter_every=2),
    Trajectory('始终看不到', None, expect='stop'),
]


def _overshoot_then_edge(side):
    """维护者在 PR #32 复现：四次过冲把转幅降到 1/16，随后屏边提示保持 7 次，第 12 次转到画内。"""
    far = [('reward_right_far', (1500, 300)), ('reward_left_far', (420, 300))]
    edge = 'reward_right_edge'
    if side == 'left':
        far = [('reward_left_far', (420, 300)), ('reward_right_far', (1500, 300))]
        edge = 'reward_left_edge'
    views = [far[i % 2] for i in range(5)] + [(edge, None)] * 7 + [('reward_walk', (960, 300))]
    return Trajectory(f'过冲缩小转幅后屏边持续（{"右" if side == "right" else "左"}）', 0, by_turn=views)


TRAJECTORIES += [_overshoot_then_edge('right'), _overshoot_then_edge('left')]


def _negatives(tr):
    S = tr.Scene
    walk = S('reward_walk', reward_marker=(960, 300))
    return [
        Trajectory('单帧误识别（右）', None, script=[S('reward_world')]*3+[walk]+[S('reward_world')]*2,
                   expect='stop'),
        Trajectory('方向矛盾（左右交替）', None, expect='stop',
                   script=[S('reward_world')]*2+[S('reward_left_far', reward_marker=(300, 300)),
                                                 S('reward_right_far', reward_marker=(1620, 300))]*400),
        Trajectory('未知页面', None, script=[S()]*400, expect='stop'),
        Trajectory('搜索中战斗仍在', None, event=(2, 'battle'), expect='stop'),
        Trajectory('搜索中出现领奖页', None, event=(2, 'single'), expect='stop'),
        Trajectory('搜索中撤销授权', None, event=(2, 'revoke'), expect='stop'),
        Trajectory('搜索中角色被接管（暂停）', None, event=(2, 'pause'), expect='stop'),
    ]


def run(tr, traj):
    """返回 dict(found, turns, timeout, wrong, error)。"""
    with TemporaryDirectory() as directory:
        root = Path(directory)
        journal = ActionJournal(root/'pending.json', root/'legacy.txt')
        now = [0.]
        task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.DOUBLE}, info_set=Mock(), paused=False,
                               sleep=lambda dt: now.__setitem__(0, now[0]+dt))
        world = World(tr, traj, task)
        world.script[:0] = [tr.Scene('enter', (1675, 987), 240, 4)]*3

        def guard():
            if task.paused:
                raise RuntimeError('活动已暂停，停止按键')

        def combat(*args, **kw):
            world.script = [s for s in world.script if s.page != 'battle']
            return '模拟战斗结束'
        native = SimpleNamespace(click_client=world.click, activity_keys=world.keys, training_turn=world.turn)
        error = None
        with patch.object(tr, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(tr.combat, 'run_combat', autospec=True, side_effect=combat):
            try:
                tr.execute(task, native, Mock(), journal, world.sample, guard)
            except Handoff:
                pass
            except RuntimeError as exc:
                error = str(exc)
        timeout = error is not None and any(word in error for word in ('上限', '未完成', '时限'))
        return dict(found=world.found, turns=world.turned, recentered=world.recentered,
                    timeout=timeout, wrong=world.wrong, error=error, seconds=now[0],
                    confirm='training_confirm' in world.inputs)


def load(path=None):
    if path is None:
        from src.daily_flow.modules import training_run
        return training_run
    spec = importlib.util.spec_from_file_location('training_run_under_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def table(tr):
    rows = [(t, run(tr, t)) for t in TRAJECTORIES + _negatives(tr)]
    return rows


def main(argv):
    tr = load(argv[1] if len(argv) > 1 else None)
    rows = table(tr)
    print(f"{'轨迹':<22}{'找到':>4}{'转向':>6}{'回中':>6}{'超时':>4}{'误输入':>6}  末次错误")
    for t, r in rows:
        print(f"{t.name:<22}{int(r['found']):>4}{r['turns']:>6}{r['recentered']:>6}{int(r['timeout']):>4}"
              f"{r['wrong']:>6}  {(r['error'] or '')[:90]}")
    total = {k: sum(int(r[k]) for _, r in rows) for k in ('found', 'turns', 'timeout', 'wrong')}
    print('合计', total)


if __name__ == '__main__':
    main(sys.argv)
