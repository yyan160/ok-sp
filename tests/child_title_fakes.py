"""子会话标题进入的测试替身：画面文字取自真实标题画面的识别结果，时间由测试推进，不访问窗口或键鼠。

真实的部分：标题识别、输入驱动、适配器和取帧检查。替身：OCR、起始页识别、agent 和执行器。
"""
import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src import child_session_runtime as rt
from src import child_start, child_title
from tests.child_agent_fakes import FakeAgentClient

HAS_OK = importlib.util.find_spec('ok') is not None
if HAS_OK:
    import numpy as np
    from ok import Box
    from ok.task.exceptions import TaskDisabledException

TITLE = (
    ('白银之城', 737, 424, 420, 146, .96), ('公告', 1832, 256, 50, 32), ('设置', 1832, 357, 50, 30),
    ('登出', 1827, 452, 56, 37), ('修复', 1830, 556, 52, 32), ('退出', 1830, 981, 52, 30),
    ('批准文号:国新出审(2025)2489号出版物号:ISBN978-7-498-16063-8', 686, 985, 544, 20, .99),
    ('著作权人:上海乐元素世界科技有限公司出版单位上海双盟网络科技有限公司', 656, 1009, 606, 19, .99),
    ('16+', 1716, 90, 50, 30, .99), ('适龄提示', 1780, 90, 80, 30, .99), ('版本号：1.0.0.36', 1620, 1040, 220, 24),
)
PROMPT = ('CLICK TO START', 750, 752, 419, 21)
PROMPT_POINT, WAKE_POINT = (960, 762), rt.TITLE_ENTRY_CENTER
# 标题上的弹窗：标题的文字仍能读到。
POPUPS = {
    'announcement': (('停服维护公告', 820, 300, 280, 40), ('我知道了', 900, 860, 120, 36)),
    'login expired': (('登录已过期，请重新登录', 760, 520, 400, 36), ('确定', 930, 640, 60, 32)),
    'server full': (('服务器已满，正在排队', 780, 520, 360, 36),),
    'update required': (('检测到新版本，请更新后重新启动游戏', 700, 520, 520, 36), ('退出游戏', 900, 640, 120, 32)),
}
SCENES = {
    'static': TITLE, 'prompt': (*TITLE, PROMPT), 'loading': (('正在载入', 1700, 1000, 120, 30),), 'black': None,
    'home': (('主线任务', 60, 160, 120, 30),), 'menu': (('漫游', 520, 460, 60, 30),),
    'submenu': (('角色', 200, 80, 80, 30),),  # 有 Esc 图标的游戏内页面
    'overlay': (('点击空白处关闭', 860, 960, 200, 30),), 'battle': (('普通攻击', 1500, 900, 100, 30),),
    'unreadable popup': TITLE[1:],  # 弹窗的字读不出来：只剩两侧菜单和底部文字
    'unreadable popup beside prompt': (*TITLE[1:], PROMPT),  # 同上，但弹窗没有盖住提示
    **{f'{name} over prompt': (*TITLE, PROMPT, *boxes) for name, boxes in POPUPS.items()},
    **{f'{name} over static': (*TITLE, *boxes) for name, boxes in POPUPS.items()},
}


def boxes(items):
    return [Box(x, y, w, h, confidence=rest[0] if rest else 1., name=name) for name, x, y, w, h, *rest in items]


class Game(FakeAgentClient):
    """frames 是接下来各张画面，最后一张一直重复；画面可以是 SCENES 的键，也可以是替代读取的函数。"""

    def __init__(self, *frames, size=(1920, 1080)):
        super().__init__(size)
        self.clicks, self.after, self.replies = [], [], {}
        self.show(*frames)

    def show(self, *frames):
        self.frames = list(frames)

    def next(self):
        return self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]

    def call(self, cmd, **kwargs):
        if cmd == 'window_info':
            return {'exists': self.state['exists']}
        action = self.replies.get(cmd)
        if action == 'refuse':
            self.calls.append((cmd, kwargs))
            return {'error': 'not sent: target point is covered'}
        reply = super().call(cmd, **kwargs)
        if cmd == 'click' and not reply.get('error'):
            self.clicks.append((kwargs['x'], kwargs['y']))
            if self.after:
                self.show(*self.after.pop(0))
        if action == 'lose':
            raise OSError('lost reply')
        return reply


class F10Keys:
    """代替键盘监听。tap() 是一次短按：只有正在监听的才收得到，随后读取按键状态已经是松开。"""

    def __init__(self):
        self.active, self.opened = [], 0

    def listen(self, pressed):
        listener = SimpleNamespace(stop=lambda: self.active.remove(entry))
        entry = pressed
        self.active.append(entry)
        self.opened += 1
        return listener

    def tap(self):
        for pressed in list(self.active):
            pressed()


class Executor:
    """TaskExecutor 中标题进入用到的成员。"""

    def __init__(self):
        self.feature_set, self._last_frame_time = None, 1000.
        self.paused = self.stopped = False
        self.current_task = self.interaction = None

    def check_enabled(self, check_pause=True):
        if self.stopped:
            raise TaskDisabledException()

    def blocked_by_pause(self):
        return self.paused


class Task:
    __module__ = 'src.tasks.ActivityTask'
    name, paused = '咖啡工坊', False

    def __init__(self, case):
        self.case, self.executor, self.info = case, Executor(), {}
        self.scene, self.runs = None, 0

    def next_frame(self):
        self.executor.check_enabled()
        self.case.now += self.case.frame_cost
        scene = self.case.game.next()
        frame = scene(self) if callable(scene) else self.frame(scene)
        self.executor._last_frame_time += 1
        return frame

    def frame(self, scene):
        self.scene = scene
        width, height = self.case.game.state['width'], self.case.game.state['height']
        pixels = np.zeros((height, width, 3), np.uint8)
        if SCENES[scene] is not None:
            pixels[:, ::2] = 120
        return pixels

    def ocr(self, frame=None, **kwargs):
        self.case.now += self.case.ocr_cost
        if self.case.on_ocr:
            self.case.on_ocr()
        assert frame.shape == (1080, 1920, 3)
        return boxes(SCENES[self.scene])

    def sleep(self, seconds):
        self.executor.check_enabled()
        self.case.now += seconds
        if self.case.on_sleep:
            self.case.on_sleep()

    def info_set(self, key, value):
        self.info[key] = value

    def run(self):
        self.runs += 1


def enter(adapter, *views):
    """跳过画面识别：依次使用给出的识别结果，最后一项一直重复。返回 (结果, 用到的结果数)。"""
    clock, left, used = [0.], list(views), []

    def look(entry):
        clock[0] += 2
        entry.frame_at = clock[0]
        used.append(left.pop(0) if len(left) > 1 else left[0])
        return used[-1]
    executor = SimpleNamespace(check_enabled=lambda check_pause=True: None, blocked_by_pause=lambda: False)
    task = SimpleNamespace(executor=executor, paused=False, sleep=lambda seconds: None, info_set=lambda key, value: None)
    with patch.object(child_title, '_task_needs_title_entry', return_value=True), \
            patch.object(child_start, '_listen_f10', F10Keys().listen), \
            patch.object(child_title.TitleEntry, 'look', look), \
            patch.object(child_title, 'time', SimpleNamespace(monotonic=lambda: clock[0])):
        return child_title.ensure_title_entered(adapter, task, child_start.join(None)), len(used)


CONFIRM, WAKE, HOME, LOADING = ('confirm', PROMPT_POINT), ('wake', WAKE_POINT), ('page', 'home'), ('other', None)


@unittest.skipUnless(HAS_OK, '需要 ok-script')
class TitleCase(unittest.TestCase):
    frame_cost, ocr_cost = .4, .2

    def setUp(self):
        self.now, self.on_ocr, self.on_sleep = 0., None, None
        self.game, self.adapter = None, None
        self.addCleanup(rt.INTERRUPTIONS.clear)
        self.f10 = self.start(patch.object(rt, '_f10_pressed', return_value=False))
        self.start(patch.object(child_start, '_f10_pressed', self.f10))
        self.keys = F10Keys()
        self.start(patch.object(child_start, '_listen_f10', self.keys.listen))
        self.og = SimpleNamespace(executor=None)
        self.start(patch('ok.og', self.og))
        self.start(patch.object(rt, 'time', SimpleNamespace(sleep=self.advance)))
        for module in (child_title, child_start):
            self.start(patch.object(module, 'time', SimpleNamespace(monotonic=lambda: self.now)))
        self.start(patch.object(child_title, 'LOAD_TIMEOUT', 30.))
        for name in ('std', 'mean'):  # 黑屏判断只抽样统计，否则每张整帧画面要几十毫秒
            self.start(patch.object(np, name, lambda pixels, real=getattr(np, name): real(pixels[::9, ::7])))
        # 用普通函数替换：Mock 会保留每次传入的整帧画面。
        self.start(patch.object(child_title, 'task_start_page',
                                lambda frame, task: task.scene if task.scene in ('home', 'menu') else None))

    def start(self, mocker):
        self.addCleanup(mocker.stop)
        return mocker.start()

    def advance(self, seconds):
        self.now += seconds

    def play(self, *frames, **kwargs):
        """新的游戏、agent 和适配器。"""
        self.game = Game(*frames, **kwargs)
        window = SimpleNamespace(hwnd=0, visible_monitors=[], is_child_session=True)
        capture = SimpleNamespace(client=self.game, hwnd_window=window)
        self.adapter = rt.ChildSessionAdapter(capture, window, self.game)
        return self.game

    def restart(self, pid, *frames):
        """游戏重启：同一个 agent，新的进程和窗口。"""
        self.game.state.update(game_pid=pid, hwnd=pid + 1000, match_hwnds=[pid + 1000])
        self.game.show(*frames)

    def launch(self, task=None):
        """按 TaskExecutor 的顺序启动一个任务：准备阶段成功后才执行 run()。"""
        task = task or Task(self)
        executor = task.executor
        executor.current_task, executor.interaction = task, self.adapter
        self.game.call('ok_clear_stop')
        rt._wrap_prepare_task_for_run(lambda *args: None)(executor, False)
        try:
            task.run()
        finally:
            executor._ok_run_handover.close()
        return task

    def refuse(self, pattern, task=None):
        """任务没有开始，驱动已经清理，返回这个任务。"""
        task = task or Task(self)
        with self.assertRaisesRegex(RuntimeError, pattern):
            self.launch(task)
        self.assertEqual(task.runs, 0)
        self.assertIn('进入游戏｜', task.info['结果'])
        self.assert_clean()
        return task

    def assert_clean(self):
        self.assertEqual((self.adapter._drivers, self.adapter.hwnd_window.visible_monitors), ([], []))
        self.assertEqual(self.game.state['down'], [])
        self.assertEqual(self.keys.active, [])  # 键盘监听总是关闭
