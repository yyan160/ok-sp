"""真实控件贴在空白画布上，核对原色、调色、转场和任务结束提示。"""
from collections import deque
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow import color_check, frame_gate
from src.daily_flow.contracts import ModuleResult, ModuleStatus
from src.daily_flow.failure import Failure, Kind
from src.daily_flow.report import DailyReport
from tests import test_daily_result_view, test_stop_outcome

HINT = '画面颜色和游戏原来的不一样，多半开了 HDR 或显卡滤镜，关掉再试'
UNKNOWN = Failure('任务', '打开菜单', Kind.UNRECOGNIZED, '菜单入口未匹配，未点击')


class Features:
    def __init__(self):
        folder = Path(__file__).resolve().parents[1]/'assets/templates'
        self.icons = {}
        for name in ('menu_anchor', 'settings_close', 'hud_alt', 'hud_esc', 'hud_h'):
            path = next(folder.glob('sp_auto_'+name+'_1920x1080_*.png'))
            x, y = map(int, path.stem.split('_')[-2:])
            self.icons['sp_auto_'+name] = NS(x=x, y=y, mat=cv2.imdecode(np.fromfile(path, np.uint8), 1))

    def get_feature_by_name(self, frame, name):
        return self.icons.get(name)

    def frame(self, name='menu_anchor', change=lambda t: t, at=None):
        icon = self.icons['sp_auto_'+name]
        frame = np.zeros((1080, 1920, 3), np.uint8)
        x, y = at or (icon.x, icon.y)
        h, w = icon.mat.shape[:2]
        frame[y:y+h, x:x+w] = np.clip(np.rint(change(icon.mat.astype(float))), 0, 255)
        return frame


class MeasurementTests(unittest.TestCase):
    def setUp(self):
        self.features = Features()

    def measure(self, name, change, at=None):
        return color_check.measure(self.features.frame(name, change, at), self.features)

    def test_each_icon_and_channel(self):
        for name, pos in [('hud_alt', None), ('hud_esc', None), ('hud_esc', (46, 80)), ('hud_h', None),
                          ('menu_anchor', None), ('settings_close', None), ('settings_close', (1815, 19))]:
            with self.subTest(name=name, pos=pos):
                gain, offset, _, score = self.measure(name, lambda x: x, pos)
                np.testing.assert_allclose(gain, 1)
                np.testing.assert_allclose(offset, 0)
                self.assertEqual(score, 0)
                gain, offset, _, score = self.measure(name, lambda x: x*[.65, .7, .75]+[26, 29, 32], pos)
                np.testing.assert_allclose(gain, [.65, .7, .75], atol=.05)
                np.testing.assert_allclose(offset, [26, 29, 32], atol=3)
                self.assertGreater(score, 1)

    def test_filters(self):
        def gray(x):
            return x @ np.array([.114, .587, .299])[:, None]

        for change in (lambda x: 32+185*(x/255)**.8, lambda x: x*1.2, lambda x: x*.8,
                       lambda x: (x-128)*1.2+128, lambda x: (x-128)*.8+128, lambda x: 2*x-gray(x),
                       lambda x: x*[.8, 1, 1.1], lambda x: x*[1.1, 1, .8], gray):
            with self.subTest(change=change):
                self.assertGreater(self.measure('settings_close', change)[3], 1)

    def test_wrong_location_fades_and_hover(self):
        self.assertIsNone(self.measure('menu_anchor', lambda x: x*.8, (400, 287)))
        self.assertIsNone(self.measure('settings_close', lambda x: x*.4))
        faded = self.features.frame('hud_esc', lambda x: x*.72, (46, 80))
        faded[800:840, 800:840] = 250
        self.assertIsNone(color_check.measure(faded, self.features))
        icon = self.features.icons['sp_auto_settings_close'].mat
        frame = self.features.frame('settings_close', lambda x: cv2.GaussianBlur(x, (9, 9), 2))
        self.assertIsNone(color_check.measure(frame, self.features))
        # 用同一模板拼出对称的金色图案，单独核对悬停时的相邻取色。
        half = icon[:, :31]
        frame[30:91, 1740:1802] = np.hstack([half, half[:, ::-1]])*.8
        self.assertGreater(color_check.measure(frame, self.features)[3], 1)


class ResultTests(unittest.TestCase):
    def setUp(self):
        self.features = Features()
        self.dim = self.features.frame(change=lambda x: x*.8)
        self.task = NS(_result_frames=deque(maxlen=2), executor=NS(feature_set=self.features))
        self.gate = frame_gate.FrameGate()

    def feed(self, frame, task=None, gate=None):
        frame_gate.read_frame(gate or self.gate, task or self.task, NS(size=(1920, 1080)), None, capture=frame.copy)

    def test_only_the_last_two_from_the_same_gate_and_same_direction(self):
        for frame in [self.dim, self.features.frame(), self.dim, self.features.frame(change=lambda x: x*1.2),
                      self.dim, self.features.frame(change=lambda x: x*.75)]:
            self.feed(frame)
            self.assertFalse(color_check.hint(self.task, UNKNOWN))
        self.feed(self.dim)
        gate = frame_gate.FrameGate()
        self.feed(self.dim, gate=gate)
        self.assertFalse(color_check.hint(self.task, UNKNOWN))
        self.feed(self.dim, gate=gate)
        self.assertIn(HINT, color_check.hint(self.task, UNKNOWN))
        self.assertFalse(color_check.hint(self.task, UNKNOWN))

    def test_reconnect_discards_old_evidence(self):
        self.feed(self.dim)
        with patch.object(frame_gate.reconnect, 'is_reconnecting', new=lambda *_: True), \
                patch.object(frame_gate.reconnect, 'wait_for_frame', new=lambda *_: self.dim.copy()):
            self.feed(self.dim)
        self.feed(self.dim)
        self.assertFalse(color_check.hint(self.task, UNKNOWN))

    def test_frame_counter_over_the_corners(self):
        """小飞机这类软件叠在角上的字会挡住标题和叉号，盖到图标上时颜色也会对不上，所以先说这一条。"""
        for shown, found in (('GPU 52 °C 98 %', True), ('60FPS', True), ('D3D11 144 FPS', True), ('CPU21%', True),
                             ('当前设备负载：流畅', False), ('Program 60', False), ('进度 3/8', False), ('', False)):
            for side in (0, 1280):
                with self.subTest(shown=shown, side=side):
                    self.setUp()
                    for _ in range(2):
                        self.feed(self.dim)
                    with patch('src.daily_flow.ocr.read_region_words',
                               lambda f, t, x, *_: (shown,) if x == side else ()):
                        hint = color_check.hint(self.task, UNKNOWN)
                    self.assertEqual('叠着帧数或温度显示' in hint, found)
                    self.assertEqual(HINT in hint, not found)

    def test_no_check_for_other_results_or_pending(self):
        for _ in range(2):
            self.feed(self.dim)
        calls = []
        with patch.object(color_check, 'measure', new=lambda *_: calls.append(1)):
            for kind in Kind:
                pending = kind in (Kind.UNRECOGNIZED, Kind.TIMEOUT)
                self.assertFalse(color_check.hint(self.task, Failure('任务', '', kind, '', pending=pending)))
        self.assertFalse(calls)
        self.assertIn(HINT, color_check.hint(self.task, Failure('任务', '', Kind.TIMEOUT, '等待下一步画面超时')))

    def test_daily_keeps_the_original_advice_and_only_saves_the_result(self):
        entry, emit = test_daily_result_view.load_task()
        task = entry.DailyUnifiedTask()
        task.executor.feature_set = self.features
        task.config = {**task.default_config, '保存执行报告': False}
        report = DailyReport.create()
        report.modules.append(ModuleResult('mail', ModuleStatus.FAILED, '邮件', note='未确认返回主界面。'))
        original = report.to_observation().headline

        def run():
            self.feed(self.dim, task)
            self.feed(self.dim, task)
            return report.finish('failed')

        with patch.object(entry, 'DailyOrchestrator', new=lambda *a, **k: NS(run=run)), \
                patch.object(entry, 'load_local_profiles', return_value={}):
            task.run()
        view = emit.call_args.args[1]
        self.assertIsNone(task._result_frames)
        self.assertEqual(task.info[entry.HEADLINE], original+'。'+HINT)
        self.assertEqual(view.headline, task.info[entry.HEADLINE])
        self.assertEqual(view.detail.count(HINT), 1)
        self.assertNotIn(HINT, str(report.saved_dict()))


class TaskTests(test_stop_outcome.RunCase):
    def test_import_problem_uses_the_same_advice(self):
        sys.modules.pop('src.tasks.GachaTask', None)
        task, features = self.make('GachaTask'), Features()
        task.order = NS(result=NS())
        self.bind(task, NS(hwnd_window=self.window), NS(feature_set=features))
        dim = features.frame(change=lambda x: x*.8)
        gate = frame_gate.FrameGate()
        task._result_frames = deque(maxlen=2)
        for _ in range(2):
            frame_gate.read_frame(gate, task, NS(size=(1920, 1080)), None, capture=dim.copy)
        task.show_outcome(RuntimeError('主菜单里没找到「破幕」'))
        self.assertIn(HINT, task.order.result.problem[1])
        self.assertEqual(task.info['结果'].count(HINT), 1)

    def test_activity_keeps_frames_for_the_daily_conclusion(self):
        task, features = self.make('ActivityTask', 'CoffeeTask'), Features()
        native = NS(hwnd_window=self.window, target=7, size=(1920, 1080), point=None, check=lambda: None)
        self.bind(task, native, NS(method=NS(hwnd_window=self.window), feature_set=features))
        features.check_size = features.feature_exists = lambda _: True
        task.within = NS(_result_frames=deque(maxlen=2), executor=task.executor)
        task.next_frame = features.frame(change=lambda x: x*.8).copy
        task.player = lambda: NS(step=lambda *_: dict(page='unknown'))
        now = [0.]
        task.sleep = lambda seconds: now.__setitem__(0, now[0]+seconds)
        with patch('src.daily_flow.activities.monotonic', lambda: now[0]), \
                patch('src.daily_flow.modules.activity_nav.observe', lambda *a, **k: None), \
                patch('src.daily_flow.activities.check_task_runtime', lambda task: None):
            self.assertNotIn(HINT, self.finish(task))
        self.assertEqual(task.outcome.kind, Kind.UNRECOGNIZED)
        self.assertIn(HINT, color_check.hint(task.within, task.outcome))

    def test_failure_keeps_exception_and_releases_frames_between_runs(self):
        task, features = self.make('CombatTask'), Features()
        self.bind(task, NS(hwnd_window=self.window, size=(1920, 1080)), NS(feature_set=features))
        dim = features.frame(change=lambda x: x*.8)
        error = RuntimeError('操作模式未确认，不继续执行')

        def fail(native, lease, journal):
            gate = frame_gate.FrameGate()
            for _ in range(count):
                frame_gate.read_frame(gate, task, native, None, capture=dim.copy)
            raise error

        def missing(*args):
            raise OSError

        task.run_flow = fail
        for count, broken, expected in ((2, False, 1), (1, False, 0), (2, True, 0)):
            if broken:
                features.get_feature_by_name = missing
            line = self.finish(task, RuntimeError)
            self.assertIs(self.error, error)
            self.assertIn('页面未识别', line)
            self.assertEqual(line.count(HINT), expected)
            self.assertEqual(self.shown[-1].detail.count(HINT), expected)
            self.assertIsNone(task._result_frames)
