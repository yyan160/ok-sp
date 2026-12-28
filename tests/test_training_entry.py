"""历练导航与执行共用授权规则，仍在每次输入前复核。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.modules import training_nav as nav, training_run as run


class TrainingEntryTests(unittest.TestCase):
    def test_original_imports_share_the_same_rules_and_exceptions(self):
        self.assertIs(nav.Scene, run.Scene)
        self.assertIs(nav.authorized, run.authorized)
        self.assertIs(nav.TrainingSkip, run.TrainingSkip)
        self.assertTrue(issubclass(run.LimitReached, run.TrainingSkip))
        self.assertTrue(issubclass(run.TargetUnavailable, run.TrainingSkip))
        task = SimpleNamespace(config={run.ALLOW: True})
        for rate, expected in ((run.SINGLE, 30), (run.DOUBLE, 60), ('未知', None)):
            task.config[run.RATE] = rate
            self.assertEqual(run.cost(task), expected)
            self.assertEqual(nav.authorized(task), expected is not None)

    def test_authorization_is_rechecked_after_sampling_before_dispatch(self):
        for enabled, rate in ((False, run.SINGLE), (1, run.SINGLE), ('是', run.DOUBLE), (True, None), (True, '三倍')):
            with self.subTest(enabled=enabled, rate=rate):
                task = SimpleNamespace(config={run.ALLOW: True, run.RATE: run.SINGLE},
                                       sleep=lambda _: None, _daily_simple_confirmed=True)
                menu = nav.Scene('menu', (559, 481))
                def sample():
                    task.config.update({run.ALLOW: enabled, run.RATE: rate})
                    return menu

                native = Mock()
                lease = SimpleNamespace(assert_valid=lambda: None)
                journal = SimpleNamespace(assert_clear=lambda: None)
                with self.assertRaisesRegex(RuntimeError, '允许消耗精力'):
                    nav.prepare(task, native, lease, journal, sample, lambda: None)
                native.send_reward_point.assert_not_called()
                native.send_reward_esc.assert_not_called()

    def test_navigation_timeout_preserves_the_original_skip_exception(self):
        task = SimpleNamespace(sleep=lambda _: None)
        with patch.object(nav, 'monotonic', side_effect=[0., 0., 8.]):
            with self.assertRaisesRegex(run.TrainingSkip, '未确认历练入口'):
                nav.prepare(task, None, None, None, nav.Scene, lambda: None)
