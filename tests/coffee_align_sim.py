"""咖啡工坊传送落地后的对正与靠近：合成场景。只用模拟时钟、替身画面与输入记录，不读截图、不连游戏。

平面几何均为合成假设：柜台相对角色的横向偏移 L 与纵深 D 按简单透视换算成杯子横坐标，
交互提示按距离出现。横移/前进步长、镜头后移都不是实测值，只用于比较同一组场景在修改前后的
到达提示次数、动作序列、误输入次数与驱动参数违规次数。到达提示只代表交给原入店流程，不代表实机成功。

复跑（修改后）：python tests/coffee_align_sim.py
对照（修改前）：python tests/coffee_align_sim.py <修改前的提交，如 origin/main>
"""
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import importlib.util
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    sys.path.insert(0, str(ROOT))

import numpy as np

from src.child_session_runtime import ChildInputBase
from src.daily_flow.modules import activity_nav, coffee_nav

CENTER_X = 831                  # 基准画面正对柜台时杯子横坐标 807–855 的中点
FOCAL, CAM_BACK = 960, 2.5      # 合成透视：x = 831 + FOCAL * L / (D + CAM_BACK)
CUP_Y, NEAR_Y = 375, 358
TRAVEL = (1618, 988)


def driver_accepts(keys, seconds, release_when=None):
    """按真实输入驱动的参数规则核对一次 activity_keys，不发送按键。

    WSL 上用子会话驱动 ChildInputBase；前台 LiveInput 规则一致（Windows 上由 test_coffee_nav 对照）。"""
    try:
        ChildInputBase.activity_keys(SimpleNamespace(_guarded_activity_keys=lambda *a: None),
                                     keys, seconds, lambda: None, release_when)
    except RuntimeError as exc:
        if str(exc) != '不支持的操作':
            raise
        return False
    return True


@dataclass
class World:
    lateral: float                    # 柜台相对角色的横向偏移，左负右正（米，合成）
    depth: float = 4.5
    strafe: float = .35               # 一次 0.12 秒横移的位移（合成）
    walk: float = .5                  # 一次 0.12 秒前进的位移（合成）
    strafe_gain: float = 1.           # 0 = 原地不动；负数 = 横移后偏差反而增大
    hide_after: dict = field(default_factory=dict)  # 第 n 次按键后丢标的帧数
    mismatch: bool = False            # 店名与杯子错列
    conflict: bool = False            # 远近两套标记指向不同柜台
    partial_prompt: bool = False      # 只看到 F 键，看不到完整提示
    jitter: bool = False              # 每隔一帧杯子与店名横坐标同时 +1（识别抖动）
    frames: int = 0
    on_map: bool = True
    clock: float = 0.
    inputs: list = field(default_factory=list)
    violations: int = 0
    wrong: int = 0
    hidden: int = 0

    def x(self):
        return round(CENTER_X + FOCAL*self.lateral/(self.depth+CAM_BACK))

    def prompt(self):
        return self.depth <= 1.5 and abs(self.x()-CENTER_X) <= 24

    def frame(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        hits = {}
        if self.on_map:
            frame[980:996, 1590:1640] = 235
            hits = {'coffee_nav_map': (1457, 61), 'coffee_nav_pin': (146, 269),
                    'coffee_nav_location': (1487, 135), 'coffee_nav_travel': TRAVEL}
        else:
            hits['hud_h'] = (335, 55)
            if self.hidden:
                self.hidden -= 1
            else:
                near = self.depth < 3
                suffix, y = ('_near', NEAR_Y) if near else ('', CUP_Y)
                self.frames += 1
                x = self.x() + (self.jitter and self.frames % 2)
                hits['coffee_nav_cup'+suffix] = (x, y)
                hits['coffee_nav_counter'+suffix] = (x+(30 if self.mismatch else -1), y+58)
                if self.conflict:
                    other = '' if near else '_near'
                    hits['coffee_nav_cup'+other] = (x+60, y)
                    hits['coffee_nav_counter'+other] = (x+59, y+58)
            if self.prompt() or self.partial_prompt and self.depth <= 1.5:
                hits['coffee_enter_key'] = (945, 565)
                if not self.partial_prompt:
                    hits['coffee_enter_hint'] = (1080, 566)
                    frame[552:568, 1058:1076] = 235
        return frame, hits

    def hit(self, hits):
        def find(name, x, y, r, b, threshold=.9):
            p = hits.get(name)
            if p and x <= p[0] < r and y <= p[1] < b:
                return p
        return find

    def keys(self, keys, seconds, guard, release_when=None):
        if not driver_accepts(keys, seconds, release_when):
            self.violations += 1
            raise RuntimeError('不支持的操作')
        guard()
        self.inputs.append('+'.join(keys))
        self.clock += seconds
        x = self.x()
        if self.mismatch or self.conflict or self.partial_prompt and self.depth <= 1.5:
            self.wrong += 1           # 目标不可信或已见部分提示时，任何移动都算误输入
        if keys == ('a',):
            self.wrong += x >= 807
            self.lateral += self.strafe*self.strafe_gain
        elif keys == ('d',):
            self.wrong += x <= 855
            self.lateral -= self.strafe*self.strafe_gain
        elif keys == ('w',):
            self.wrong += not 807 <= x <= 855
            self.depth = max(.5, self.depth-self.walk)
        else:
            self.wrong += 1
        self.hidden = self.hide_after.get(sum(k in ('a', 'd', 'w') for k in self.inputs), 0)

    def click(self, name, target, guard):
        self.inputs.append(name)
        self.clock += .1
        if name == 'activity_travel' and self.on_map:
            self.on_map = False
        else:
            self.wrong += 1


def load(ref=None):
    """返回 (activity_nav, coffee_nav)。给出提交时从 git 读取当时的两个文件，用于对照修改前。"""
    if ref is None:
        return activity_nav, coffee_nav
    mods = []
    tmp = Path(tempfile.mkdtemp())
    for name in ('coffee_nav', 'activity_nav'):
        src = subprocess.run(['git', 'show', f'{ref}:src/daily_flow/modules/{name}.py'], cwd=ROOT,
                             check=True, capture_output=True, text=True, encoding='utf-8').stdout
        path = tmp/f'old_{name}.py'
        path.write_text(src, encoding='utf-8')
        spec = importlib.util.spec_from_file_location(f'old_{name}', path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mods.append(mod)
    old_coffee, old_nav = mods
    old_nav.coffee_nav = old_coffee
    old_nav.ROUTES = {**old_nav.ROUTES, 'coffee': old_coffee}
    return old_nav, old_coffee


def run(world, modules=None):
    nav, coffee = modules or load()
    task = Mock(executor=None)
    task.ocr.return_value = []    # 部分提示：文字读不出来
    task.sleep.side_effect = lambda s: setattr(world, 'clock', world.clock+s)
    native = SimpleNamespace(activity_keys=world.keys, click_client=world.click, send_reward_esc=Mock())
    frames = []

    def read_frame():
        frame, hits = world.frame()
        frames.append(hits)
        return frame

    def matcher(frame):
        return world.hit(frames[-1])

    real_observe = nav.observe

    def observe(mode, frame, task, hit, local_only=False):
        # 场景从地图页开始，只核对当前帧的本地目标，不读主菜单。
        return real_observe(mode, frame, task, hit, local_only=True)

    with patch.object(nav, 'monotonic', lambda: world.clock), patch.object(nav, 'observe', observe):
        status = nav.navigate('coffee', ('travel', TRAVEL), task, native,
                              Mock(assert_clear=Mock()), Mock(), read_frame, matcher)
    return {'status': status, 'ready': status is None, 'inputs': world.inputs[1:],
            'seconds': round(world.clock, 1), 'wrong': world.wrong, 'violations': world.violations}


SCENARIOS = {
    '正对': lambda: World(0.),
    '左偏': lambda: World(-1.),
    '右偏': lambda: World(1.),
    '左偏丢标恢复': lambda: World(-1., hide_after={1: 3}),
    '右偏丢标恢复': lambda: World(1., hide_after={1: 3}),
    '纠偏中长时间丢标': lambda: World(-1., hide_after={1: 400}),
    '前进中偏出后再对正': lambda: World(.15, strafe=.1),
    '纠偏步长过小（次数上限）': lambda: World(-1., strafe=.06),
    '左偏识别抖动 1 像素': lambda: World(-1., jitter=True),
    '右偏识别抖动 1 像素': lambda: World(1., jitter=True),
    '左偏无进展': lambda: World(-1., strafe_gain=0.),
    '右偏无进展': lambda: World(1., strafe_gain=0.),
    '左偏偏差增大': lambda: World(-1., strafe_gain=-1.),
    '右偏偏差增大': lambda: World(1., strafe_gain=-1.),
    '左偏越过目标': lambda: World(-.5, strafe=1.4),
    '右偏越过目标': lambda: World(.5, strafe=1.4),
    '错列（店名不在杯下）': lambda: World(-1., mismatch=True),
    '远近标记指向两处': lambda: World(-1., conflict=True),
    '正对但另一套标记指向别处': lambda: World(0., conflict=True),
    '只见部分交互提示': lambda: World(0., partial_prompt=True),
}


def table(ref=None):
    modules = load(ref)
    rows = []
    for name, make in SCENARIOS.items():
        r = run(make(), modules)
        rows.append((name, r))
    return rows


if __name__ == '__main__':
    ref = sys.argv[1] if len(sys.argv) > 1 else None
    print('| 场景 | 到达提示 | 动作序列 | 误输入 | 驱动违规 | 模拟秒 | 结果 |')
    print('| --- | --- | --- | --- | --- | --- | --- |')
    for name, r in table(ref):
        seq = ' '.join(r['inputs']) or '无'
        print(f"| {name} | {'是' if r['ready'] else '否'} | {seq} | {r['wrong']} | {r['violations']} "
              f"| {r['seconds']} | {r['status'] or '交给入店流程'} |")
