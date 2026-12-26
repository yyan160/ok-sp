"""活动按需加载和导航约束。只用模拟任务，不发送游戏输入。"""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow import activities
from src.daily_flow.modules import activity_nav as nav


def _check_loading(mode):
    """在独立进程里走到建立玩家对象之前，分别记录未领奖、已配置领奖和导航时的依赖。"""
    def snapshot():
        names = ('coffee_nav', 'vine_nav', 'riding_nav', 'riding', 'riding_tracks',
                 'coffee_reward', 'vine_reward', 'riding_reward')
        return sorted(name for name in names if 'src.daily_flow.modules.' + name in sys.modules)

    config = {'总超时（秒）': 60, '末关额外次数': 0, '当前关为末关': False, '通关后进入下一关': False}
    task = SimpleNamespace(config=config, executor=SimpleNamespace(feature_set=None), info_set=Mock())
    check = unittest.TestCase()
    check.assertEqual(snapshot(), [])
    for count in (0, 1):
        config['领取次数'] = count
        player = Mock(side_effect=StopIteration)
        with check.assertRaises(StopIteration):
            activities.run_activity(task, None, None, None, mode, player, ())
        player.assert_called_once_with()
        check.assertEqual(snapshot(), [mode + '_reward'] if count else [])
    route = nav.ROUTES[mode]
    with patch.object(route, 'step', return_value=('ready', None)) as step:
        check.assertEqual(nav.observe(mode, None, task, None, local_only=True), ('ready', None))
        step.assert_called_once()
    check.assertEqual(snapshot(), [mode + '_nav', mode + '_reward'])


class ActivityDispatchTests(unittest.TestCase):
    def test_only_selected_modules_are_loaded(self):
        root = Path(__file__).resolve().parents[1]
        for mode in ('coffee', 'vine'):
            with self.subTest(mode=mode):
                probe = subprocess.run(
                    [sys.executable, '-B', '-X', 'utf8', '-c',
                     'import sys; from tests.test_activity_dispatch import _check_loading; _check_loading(sys.argv[1])',
                     mode],
                    cwd=root, capture_output=True, encoding='utf-8', timeout=30)
                self.assertEqual(probe.returncode, 0, probe.stderr)

    def test_unknown_mode_cannot_choose_a_module(self):
        with patch('src.daily_flow.activity_catalog.import_module') as load:
            for mode in ('riding', 'other'):
                with self.subTest(mode=mode), self.assertRaises(KeyError):
                    nav.ROUTES[mode]
                with self.subTest(mode=mode), self.assertRaises(KeyError):
                    activities.run_activity(None, None, None, None, mode, None, ())
            load.assert_not_called()

    def test_middle_label_is_only_a_landmark(self):
        self.assertEqual(list(nav.CARDS), ['coffee', 'riding', 'vine'])
        self.assertNotIn('riding', nav.CARD_ART)
        self.assertEqual(set(nav.ROUTES), {'coffee', 'vine'})

    def test_coffee_requires_both_entry_templates(self):
        for missing in ('sp_auto_coffee_enter_hint', 'sp_auto_coffee_enter_key'):
            task, native = Mock(), Mock()
            task.executor.feature_set.feature_exists.side_effect = lambda key: key != missing
            result = nav.navigate('coffee', ('menu', 'esc'), task, native, None, None, None, None)
            self.assertIn('模板不完整', result)
            self.assertEqual(native.mock_calls, [])

    def test_route_limits_and_replay_mapping(self):
        for mode, limit in (('coffee', 8), ('vine', 12)):
            self.assertIs({**nav.ROUTES}[mode], nav.ROUTES[mode])
            native = Mock()
            journal = Mock(assert_clear=Mock())
            with patch.object(nav, 'observe', return_value=('approach', 'w')):
                result = nav.navigate(mode, ('approach', 'w'), Mock(), native, journal, Mock(), Mock(), Mock())
            self.assertIn('已停止前进', result)
            self.assertEqual(native.activity_keys.call_count, limit)
