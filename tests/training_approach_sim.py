"""历练战后近点对齐的连续合成轨迹。只用模拟时钟、替身画面与输入记录，不读截图、不连游戏。

平面几何均为合成假设：角色位置与朝向、标记横坐标按简单透视换算，交互提示按半径出现。
步长、转角、提示半径都不是实测值，只用于比较同一组轨迹在修改前后的到达提示次数、
动作数、左右来回次数、超时次数、误输入次数与 F 次数。F 只代表按键意图，不代表到账。

复跑（修改后）：python tests/training_approach_sim.py
对照（修改前）：git show 8f779d3:src/daily_flow/modules/training_run.py > old_run.py
               python tests/training_approach_sim.py old_run.py
"""
from dataclasses import dataclass, field, replace
from math import cos, hypot, radians, sin
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import importlib.util
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.daily_flow.journal import ActionJournal
from src.child_session_runtime import ChildInputBase


def driver_accepts(keys, seconds, release_when=None):
    """按真实输入驱动的参数规则核对一次 activity_keys，不发送按键。

    前台 LiveInput 与子会话 ChildInputBase 的规则相同（见 test_training_reward_approach）。"""
    try:
        ChildInputBase.activity_keys(SimpleNamespace(_guarded_activity_keys=lambda *a: None),
                                     keys, seconds, lambda: None, release_when)
    except RuntimeError as exc:
        if str(exc) != '不支持的操作':
            raise
        return False
    return True

FOCAL = 960                     # 合成透视：dx = FOCAL * 横向 / (纵深 + 镜头后移)
CAM_BACK = 2.5                  # 第三人称镜头在角色身后（合成假设）
TURN_DEG = {'small': 8, 'far': 25, 'edge': 40}
MOVE_KEYS = ('w', 'a', 'd')
TURN_NAMES = {'left', 'right', 'left_small', 'right_small', 'left_edge', 'right_edge', 'left_far', 'right_far'}


class Handoff(Exception):
    """F 已发送（按键意图）。轨迹在此结束，不进入领取页。"""


@dataclass
class Trajectory:
    name: str
    target: tuple                     # (横向, 纵深) 米；角色起点 (0,0)，朝向 0 度
    yaw: float = 0.                   # 起始朝向（度，正为右）
    w_step: float = .6                # 每 0.12 秒 W 前进
    strafe: float = .4                # 每 0.12 秒 A/D 横移
    radius: float = 1.2               # 交互提示半径
    cam: float = CAM_BACK             # 镜头在角色身后的距离；0 表示近处透视放大更明显
    no_distance: bool = False         # 距离读数缺失
    drift: float = 0.                 # 每次 W 后朝向偏移（度，正为右），模拟边走边偏
    # 以下扰动均从第 N 次移动（W/A/D）之后的第一帧开始
    distance_jump: tuple | None = None    # (N, 帧数, 读数)
    occlude: tuple | None = None      # (N, 帧数)：标记被遮挡
    flash_prompt: int | None = None   # N：单独闪现一帧交互提示
    prompt_gone: bool = False         # 连续两帧提示后，F 前一帧提示消失
    rival: tuple | None = None        # (N, 帧数, 画面)：竞争目标、未知画面或别处标记
    pause_at: int | None = None       # 第 N 次移动后触发 F10（紧急停止）
    frozen: object = None             # 按键后画面始终不变（真实画面，不算注入）
    expect: str = 'prompt'            # prompt / stop
    script: list = field(default_factory=list)


class World:
    def __init__(self, tr, traj, task):
        self.tr, self.t, self.task = tr, traj, task
        self.x = self.z = 0.
        self.yaw = traj.yaw
        self.frames = 0
        self.samples = []
        self.scripted = []            # 来自脚本的帧：其真值即该帧本身
        self.fake = []                # 与真实画面不符的注入帧（竞争目标、别处标记、闪现提示）
        self.inputs = []
        self.wrong = 0
        self.near_hint = None
        self.prompt_frames = 0        # 真实画面出现交互提示的帧数（到达提示）
        self.violations = 0           # 输入驱动会拒绝的按键参数
        self.f = 0
        self.gone = False
        self.script = list(traj.script)

    # --- 几何 -----------------------------------------------------------
    def relative(self):
        tx, tz = self.t.target
        ax, az = tx-self.x, tz-self.z
        r = radians(self.yaw)
        lx = ax*cos(r) - az*sin(r)
        lz = ax*sin(r) + az*cos(r)
        return lx, lz, hypot(ax, az)

    def truth(self):
        tr = self.tr
        lx, lz, d = self.relative()
        if d <= self.t.radius and lz > -.2:
            return tr.Scene('reward_prompt')
        side = 'right' if lx >= 0 else 'left'
        depth = lz + self.t.cam
        if lz <= .1 or abs(FOCAL*lx/depth) > 600:
            return tr.Scene('reward_'+side+'_edge')
        dx = round(FOCAL*lx/depth)
        marker = (960+dx, 300)
        distance = None if self.t.no_distance else round(d)
        if abs(dx) <= 180:
            return tr.Scene('reward_walk', reward_marker=marker, reward_distance=distance)
        hint = self.near_hint
        if hint is not None and abs(dx) <= 295 and abs(marker[0]-hint[0]) <= 180:
            return tr.Scene('reward_adjacent', reward_marker=marker, reward_distance=distance)
        return tr.Scene('reward_'+side+('_small' if abs(dx) < 340 else '_far'),
                        reward_marker=marker, reward_distance=distance)

    def sample(self, reward):
        tr, t = self.tr, self.t
        self.frames += 1
        if self.frames == 1:
            self.since = {}
        moved = sum(k[0] in MOVE_KEYS and not k.startswith(('left', 'right')) for k in self.inputs)

        def active(spec, count):
            if spec is None or moved < spec[0]:
                return False
            first = self.since.setdefault(spec[0], self.frames)
            return self.frames - first < count
        fake = False
        from_script = bool(self.script)
        if self.script:
            view = self.script.pop(0)
        elif self.t.frozen is not None:
            view = self.t.frozen
        else:
            view = self.truth()
            if view.page == 'reward_prompt':
                self.prompt_frames += 1
                if t.prompt_gone and self.prompt_frames == 3 and not self.gone:
                    # 角色仍在滑动：第三帧起离开交互半径。
                    self.gone = True
                    self.t.radius = 0.
                    view = self.truth()
            truth = view
            if t.flash_prompt is not None and active((t.flash_prompt,), 1):
                view = tr.Scene('reward_prompt')
            if t.occlude and active(t.occlude, t.occlude[1]) and view.page != 'reward_prompt':
                view = tr.Scene('reward_world')
            if t.rival and active(t.rival, t.rival[1]):
                seq = t.rival[2] if isinstance(t.rival[2], list) else [t.rival[2]]
                view = seq[min(self.frames - self.since[t.rival[0]], len(seq)-1)]
            if (t.distance_jump and active(t.distance_jump, t.distance_jump[1])
                    and view.reward_marker is not None):
                view = tr.replace(view, reward_distance=t.distance_jump[2])
            fake = view.page != truth.page or view.reward_marker != truth.reward_marker
        self.fake.append(fake)
        self.scripted.append(from_script)
        if view.page in ('reward_walk', 'reward_adjacent') and view.reward_marker is not None:
            self.near_hint = view.reward_marker
        self.samples.append(view)
        return view

    # --- 输入 -----------------------------------------------------------
    def _check_move(self, key):
        tail = self.samples[-2:]
        ok = (len(tail) == 2 and not any(self.fake[-2:]) and all(
            v.page in ('reward_walk', 'reward_adjacent') and v.reward_marker is not None for v in tail))
        self.wrong += not ok

    def turn(self, direction, guard, *, divisor=1):
        # 与输入驱动 training_turn 的参数规则一致。
        if direction not in TURN_NAMES or divisor not in (1, 2, 4, 8, 16):
            self.violations += 1
            raise RuntimeError('历练视角方向、步长或尺寸不明')
        guard()
        last = self.samples[-1] if self.samples else self.tr.Scene()
        self.wrong += last.page in ('unknown', 'reward_prompt')
        self.inputs.append(f'{direction}:{divisor}')
        side, size = direction.split('_', 1) if '_' in direction else (direction, 'small')
        angle = TURN_DEG[size]/divisor
        self.yaw += angle if side == 'right' else -angle
        return 'turned'

    def keys(self, buttons, seconds, guard):
        if not driver_accepts(tuple(buttons), seconds):
            self.violations += 1
            raise RuntimeError('不支持的操作')
        guard()
        key = buttons[0]
        self.inputs.append(key if seconds >= .12 or key == 'f' else key+'/2')
        if key == 'f':
            self.f += 1
            truth = self.samples[-1] if self.scripted and self.scripted[-1] else self.truth()
            self.wrong += truth.page != 'reward_prompt'
            raise Handoff('f')
        self._check_move(key)
        scale = seconds/.12
        r = radians(self.yaw)
        if key == 'w':
            self.x += sin(r)*self.t.w_step*scale
            self.z += cos(r)*self.t.w_step*scale
            self.yaw += self.t.drift
        else:
            s = self.t.strafe*scale*(1 if key == 'd' else -1)
            self.x += cos(r)*s
            self.z -= sin(r)*s
        if self.t.pause_at is not None and sum(k[0] in MOVE_KEYS for k in self.inputs) >= self.t.pause_at:
            self.task.paused = True

    def click(self, name, point, guard):
        guard()
        self.inputs.append(name)
        if name == 'training_enter':
            self.script = [self.tr.Scene('battle')]*2 + self.script
            return
        self.wrong += 1
        raise AssertionError(name)


def reversals(inputs):
    lateral = [k[0] for k in inputs if k[0] in 'ad' and not k.startswith(('left', 'right'))]
    return sum(a != b for a, b in zip(lateral, lateral[1:]))


def _mirror(t):
    name = t.name.replace('（右）', '（左）') if '（右）' in t.name else t.name.replace('（左）', '（右）')
    def flip(view):
        page = view.page.replace('right', '\0').replace('left', 'right').replace('\0', 'left')
        marker = view.reward_marker and (1920-view.reward_marker[0], view.reward_marker[1])
        return replace(view, page=page, reward_marker=marker)
    rival = t.rival
    if rival:
        rival = (*rival[:2], [flip(v) for v in rival[2]] if isinstance(rival[2], list) else flip(rival[2]))
    return Trajectory(**{**t.__dict__, 'name': name, 'target': (-t.target[0], t.target[1]),
                         'yaw': -t.yaw, 'drift': -t.drift, 'rival': rival, 'script': list(t.script)})


def trajectories(tr):
    S = tr.Scene
    base = [
        Trajectory('正前方直行', (0., 7.)),
        Trajectory('正前方直行，距离缺失', (0., 7.), no_distance=True),
        Trajectory('偏前方横移后直行（右）', (.7, 5.)),
        Trajectory('近处偏前方，提示变成小转（右）', (.7, 5.), cam=0.),
        Trajectory('横移跨过目标（右）', (.25, 2.4), cam=0.),
        Trajectory('前进跨过目标后屏边提示（右）', (.4, 5.), w_step=1.3, radius=.5, cam=0.),
        Trajectory('横移后偏差增长（右）', (.7, 5.), strafe=-.4, expect='stop'),
        Trajectory('稳定远端提示需重新转向（右）', (3., 3.)),
        Trajectory('距离读数缺失（右）', (.7, 5.), cam=0., no_distance=True),
        Trajectory('距离跳变一帧（右）', (.7, 5.), distance_jump=(2, 1, 40)),
        Trajectory('距离持续跳变（右）', (.7, 5.), distance_jump=(2, 4, 40)),
        Trajectory('短暂遮挡后同一目标（右）', (.7, 5.), occlude=(2, 12)),
        Trajectory('长时间遮挡（右）', (.7, 5.), occlude=(2, 400), expect='stop'),
        Trajectory('单帧交互提示（右）', (.7, 5.), flash_prompt=2),
        Trajectory('F 前提示消失（右）', (.3, 3.), prompt_gone=True, expect='stop'),
        Trajectory('竞争目标（右）', (.7, 5.), rival=(2, 400, S()), expect='stop'),
        Trajectory('旧坐标后重现他处（右）', (.7, 5.), expect='stop',
                   rival=(2, 400, S('reward_walk', reward_marker=(1110, 100), reward_distance=5))),
        Trajectory('F10 紧急停止（右）', (.7, 5.), pause_at=2, expect='stop'),
        Trajectory('丢标后别处出现远端提示（右）', (0., 7.), expect='stop',
                   rival=(2, 400, [S('reward_world')]*3 + [S('reward_right_far', reward_marker=(1320, 150))])),
    ]
    out = []
    for t in base:
        out.append(t)
        if '（右）' in t.name:
            out.append(_mirror(t))
    # 横移不动（持续无进展）：标记固定在右侧，按键不改变画面。
    out += [Trajectory('横移无进展（右）', (.7, 5.), expect='stop',
                       frozen=S('reward_adjacent', reward_marker=(1180, 300), reward_distance=3)),
            Trajectory('横移无进展（左）', (-.7, 5.), expect='stop',
                       frozen=S('reward_adjacent', reward_marker=(740, 300), reward_distance=3))]
    return out


def run(tr, traj):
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
                raise RuntimeError('F10 紧急停止，停止按键')

        def combat(*args, **kw):
            world.script = [s for s in world.script if s.page != 'battle']
            world.frames = 0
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
        actions = [k for k in world.inputs if not k.startswith('training_')]
        return dict(arrived=world.prompt_frames > 0, f=world.f, actions=len(actions),
                    moves=sum(k[0] in MOVE_KEYS and not k.startswith(('left', 'right')) for k in actions),
                    turns=sum(k.startswith(('left', 'right')) for k in actions),
                    reversals=reversals(actions),
                    timeout=error is not None and any(w in error for w in ('秒', '时限', '上限', '未完成')),
                    wrong=world.wrong, violations=world.violations, error=error, seconds=now[0], inputs=actions,
                    pending=journal.has_pending())


def load(path=None):
    if path is None:
        from src.daily_flow.modules import training_run
        return training_run
    spec = importlib.util.spec_from_file_location('training_run_under_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv):
    tr = load(argv[1] if len(argv) > 1 else None)
    rows = [(t, run(tr, t)) for t in trajectories(tr)]
    print(f"{'轨迹':<24}{'提示':>4}{'F':>3}{'动作':>5}{'来回':>5}{'超时':>5}{'误输入':>6}{'违约':>4}{'用时':>7}  动作序列 / 末次错误")
    for t, r in rows:
        seq = ' '.join(r['inputs'])
        print(f"{t.name:<24}{int(r['arrived']):>4}{r['f']:>3}{r['actions']:>5}{r['reversals']:>5}"
              f"{int(r['timeout']):>5}{r['wrong']:>6}{r['violations']:>4}{r['seconds']:>7.1f}  {seq[:70]} | {(r['error'] or '')[:60]}")
    total = {k: sum(int(r[k]) for _, r in rows) for k in ('arrived', 'f', 'actions', 'reversals', 'timeout', 'wrong', 'violations')}
    print('合计', total)


if __name__ == '__main__':
    main(sys.argv)
