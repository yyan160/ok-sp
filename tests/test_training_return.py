"""合成画面状态，不连接游戏，不发送真实按键。"""
from types import SimpleNamespace as NS
from unittest import TestCase, skipIf
from unittest.mock import Mock, patch

from src.daily_flow.actions import ActionGateway, acquire_window_lease
from src.daily_flow.contracts import ModuleStatus
from src.daily_flow.journal import NoPendingJournal

try:
    import numpy as np
    from src.daily_flow.modules import daily_training, training_return, training_run as tr
except ModuleNotFoundError as error:
    if error.name not in ('numpy', 'cv2'):
        raise
    np = None


@skipIf(np is None, '需要便携包的视觉库')
class ReturnTests(TestCase):
    def setUp(self):
        window = NS(hwnd=19, visible_monitors=[])
        self.inputs = []
        self.native = NS(hwnd_window=window, target=19, size=(1920, 1080), check=Mock(),
                         send_reward_esc=lambda guard: self.record('esc', guard),
                         click_client=lambda key, point, guard: self.record((key, point), guard))
        ex = NS(method=NS(hwnd_window=window), interaction=NS(foreground_input=lambda: self.native),
                check_enabled=Mock(), _last_frame_time=0, feature_set=Mock())
        def frame():
            ex._last_frame_time += 1
            return NS(shape=(1080, 1920, 3))
        self.task = NS(executor=ex, check_exit_policy=Mock(), sleep=Mock(), next_frame=frame,
                       config={tr.TARGET:'日常筹备','日常筹备':tr.EXERCISE, tr.ALLOW: True, tr.RATE: tr.DOUBLE},
                       _daily_simple_confirmed=True)
        self.gateway = ActionGateway(self.task, NoPendingJournal())

    def record(self, action, guard):
        guard()
        self.inputs.append(action)

    def run_daily(self, states, keep_menu=True, training=None):
        module = daily_training.DailyTraining(tr.EXERCISE)
        if training is None:
            training = tr.TrainingSkip('未确认最高已解锁')
        with acquire_window_lease() as lease, patch.object(tr, 'run_training', side_effect=training), \
                patch.object(training_return, 'recognize', side_effect=states):
            return module.run(self.task, lease, self.gateway, keep_menu=keep_menu)

    def test_list_title_with_tighter_spacing(self):
        import cv2
        from pathlib import Path
        path = next((Path(__file__).resolve().parents[1]/'assets/templates').glob('sp_auto_todo_training_*.png'))
        title = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        features = NS(feature_exists=lambda name: True, feature_dict={'sp_auto_todo_training': NS(mat=title)})
        frame = np.zeros((1080, 1920, 3), np.uint8)
        frame[225:255, 540:600] = 200
        frame[38:95, 47:108] = title[:, :61]
        frame[38:62, 105:185] = title[:24, 61:]
        frame[62:95, 107:187] = title[24:, 61:]

        def hit(name, *args):
            return (664, 239) if name == 'training_heading' else None

        self.assertEqual(training_return.recognize(frame, self.task, features, hit), ('list', None))
        frame[62:95, 136:167] = 0   # 少一个字就不算
        self.assertIsNone(training_return.recognize(frame, self.task, features, hit))

    def test_pin_cancel_once_and_skip_to_menu(self):
        states = [('pin', (789, 642))]*4 + [('map', None)]*5 + [('list', None)]*3 + [('menu', None)]*2
        result = self.run_daily(states)
        self.assertEqual(self.inputs, [('training_cancel', (789, 642)), 'esc', 'esc'])
        self.assertEqual(result.status, ModuleStatus.SKIPPED_NO_WORK)
        self.assertTrue(result.returned_menu)
        self.assertFalse(result.returned_home)

    def test_detail_exit_and_menu_back_to_world(self):
        result = self.run_daily([('detail', None)]*3 + [('menu', None)]*3 + [('world', None)]*2, False)
        self.assertEqual(self.inputs, ['esc', 'esc'])
        self.assertEqual(result.status, ModuleStatus.SKIPPED_NO_WORK)
        self.assertTrue(result.returned_home)

    def test_no_blind_escape_or_repeated_map_input(self):
        for states, expected in (([None]*48, []), ([('map', None)]*53, ['esc']),
                                 ([('map', None)]*2+[None], [])):
            self.inputs.clear()
            result = self.run_daily(states)
            self.assertEqual(result.status, ModuleStatus.NOT_RETURNED)
            self.assertEqual(self.inputs, expected)

    def test_stop_on_stale_frame_focus_or_window_loss(self):
        for problem in ('stale', 'window', 'focus'):
            self.setUp()
            if problem == 'stale':
                self.task.executor._last_frame_time = 12
                self.task.next_frame = lambda: NS(shape=(1080, 1920, 3))
            elif problem == 'window':
                self.native.target = 13
            else:
                self.native.check.side_effect = RuntimeError('失去前台')
            result = self.run_daily([('map', None)]*5)
            self.assertEqual(result.status, ModuleStatus.FAILED)
            self.assertFalse(self.inputs)

    def test_no_recovery_after_entry_or_payment_or_normal_error(self):
        for field, status in (('entered', ModuleStatus.FAILED), ('submitted', ModuleStatus.UNCERTAIN)):
            def stop(*args, receipt, **kwargs):
                setattr(receipt, field, True)
                raise tr.TrainingSkip('不应回退')
            self.assertEqual(self.run_daily([], training=stop).status, status)
        self.assertEqual(self.run_daily([], training=RuntimeError('中断')).status, ModuleStatus.FAILED)
        self.assertEqual(self.inputs, [])

    def test_missing_settings_only_hands_off_a_verified_home_or_menu(self):
        self.task._daily_simple_confirmed = False
        with patch.object(daily_training.battle_mode, 'available', return_value=False):
            refused = self.run_daily([('list', None)]*48, training=AssertionError)
            self.assertEqual(refused.status, ModuleStatus.NOT_RETURNED)
            result = self.run_daily([('world', None)]*2, training=AssertionError)
            self.assertEqual(result.status, ModuleStatus.SKIPPED_NO_WORK)
            self.assertTrue(result.returned_home)
            self.task.config[tr.ALLOW] = False
            self.assertEqual(self.run_daily([]).status, ModuleStatus.NOT_AUTHORIZED)
        self.assertFalse(self.inputs)

    def test_unrelated_prompt_or_payment_overlay_never_becomes_cancel(self):
        frame = np.full((1080, 1920, 3), 230, dtype=np.uint8)
        names = {'training_notice', 'training_return_cancel'}
        def view():
            return training_return.recognize(frame, self.task, None,
                                             lambda k, *a: (789, 642) if k in names else None)
        self.assertIsNone(view())
        names.add('training_indirect')
        self.assertEqual(view(), ('pin', (789, 642)))
        for name in ('combat_clock', 'training_payout', 'training_done', 'training_take'):
            names.add(name)
            self.assertIsNone(view())
            names.remove(name)
