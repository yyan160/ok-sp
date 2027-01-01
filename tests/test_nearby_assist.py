"""#875 常驻入口：停在普通宝箱旁只提醒，不碰窗口、焦点和按键。画面和文字识别结果都是合成的。"""
import unittest
from unittest.mock import MagicMock, patch

try:
    from src.tasks import AssistTask as module
except ImportError as error:
    raise unittest.SkipTest(f'需要 OK 运行库：{error}')
from src import log_overlay, task_registry
from src.daily_flow.modules.exploration.nearby import Answer, Nearby
from src.look.desk_meta import common
from tests.test_chest_read import CHEST, KEY
from tests.test_nearby import THERE, scene
from tests.test_step_scene import Task as Scene

WALKING, RESTING = 0., 5.


class NearbyAssistTests(unittest.TestCase):
    def setUp(self):
        self.native = MagicMock()
        self.executor = MagicMock(scene=None, trigger_tasks=[])
        self.executor.interaction.foreground_input.return_value = self.native
        self.task = module.NearbyAssist(executor=self.executor, app=None)
        self.task.config = {**self.task.default_config, module.NEARBY_KINDS: [module.NEARBY_CHEST]}
        self.eyes = Scene()
        self.task._nearby = Nearby(self.eyes)  # 大世界判断走真实代码，文字由用例给出
        self.now, self.count, self.idle, self.f10, self.front = 100., 0, WALKING, False, True
        for target, name, new in (
                (module, 'player_idle', lambda: self.idle), (module, 'f10_down', lambda: self.f10),
                (module, 'monotonic', lambda: self.now), (self.task, 'can_run_window', lambda: True),
                (self.task, 'on_foreground', lambda: self.front)):
            self.enterContext(patch.object(target, name, new))
        self.lease = self.enterContext(patch.object(module, 'acquire_window_lease'))
        self.alert = self.enterContext(patch.object(log_overlay, 'alert'))
        self.alerting = self.enterContext(patch.object(log_overlay, 'alerting', return_value=()))
        self.executor.reset_mock()

    def run_frames(self, times=1, frame=None, **changes):
        """走真实的 Assist.run，每次一张新画面。"""
        for _ in range(times):
            shown = changes.get('shown', True)
            picture = scene(**changes) if frame is None else frame.copy()
            self.eyes.words = (KEY, CHEST) if shown else ()
            self.now += .2
            self.count += 1
            picture[0, 8 * (self.count % 200)] ^= 1
            with patch.object(self.task, 'picture', return_value=picture):
                self.last = self.task.run()

    def hints(self):
        return sum(call.args[0][0][1] == module.NEARBY_HINT for call in self.alert.call_args_list)

    def untouched(self):
        """没有占窗口，没有绑定、切前台或按键，也没有打断别的辅助。"""
        self.lease.assert_not_called()
        self.assertEqual({name for name, _, _ in self.executor.interaction.mock_calls} - {'post_enabled'}, set())  # 只问过模式
        self.assertEqual(self.native.mock_calls, [])
        self.executor.pause.assert_not_called()
        self.assertFalse(self.last)

    def test_one_hint_per_visit_while_the_player_is_still_using_the_keyboard(self):
        self.run_frames(4)
        self.assertEqual(self.hints(), 0)
        self.run_frames(20)
        self.assertEqual((self.hints(), self.task.info['状态']), (1, module.NEARBY_HINT))
        self.run_frames(6, shown=False, pose=THERE)
        self.run_frames(8, pose=THERE)
        self.assertEqual(self.hints(), 2)
        self.untouched()

    def test_hint_waits_for_other_notices_and_for_the_game_window(self):
        for wait in ('notice', 'window'):
            with self.subTest(wait=wait):
                self.task._nearby = Nearby(self.eyes)
                self.alert.reset_mock()
                self.alerting.return_value, self.front = (['别的提示'], True) if wait == 'notice' else ((), False)
                self.run_frames(8)
                self.assertEqual(self.hints(), 0)
                self.alerting.return_value, self.front = (), True
                self.run_frames(4)
                self.assertEqual(self.hints(), 1)

    def test_hint_that_could_not_be_shown_is_dropped_after_leaving(self):
        self.front = False
        self.run_frames(8)
        self.run_frames(6, shown=False, pose=THERE)
        self.front = True
        self.run_frames(4, shown=False, pose=THERE)
        self.assertEqual(self.hints(), 0)

    def test_status_follows_the_player_and_recovers_after_f10(self):
        self.run_frames(8)
        self.assertEqual(self.task.info['状态'], module.NEARBY_HINT)
        self.run_frames(6, shown=False, pose=THERE)
        self.assertEqual(self.task.info['状态'], module.NEARBY_WATCH)
        self.f10 = True
        self.run_frames(1, shown=False, pose=THERE)
        self.assertIn('F10', self.task.info['状态'])
        self.f10 = False
        self.run_frames(1, shown=False, pose=THERE)
        self.assertEqual(self.task.info['状态'], module.NEARBY_WATCH)

    def test_a_resting_player_gets_no_key_press_either(self):
        self.idle = RESTING
        self.assertIsNone(self.task.find(scene()))
        self.run_frames(20)
        self.assertEqual(self.hints(), 1)
        self.untouched()

    def test_even_a_known_chest_is_not_pressed_yet(self):
        """以后接上箱子数据、但还没接按键时，也只提醒。玩家没松手时连窗口都不占。"""
        with patch.object(self.task, 'find', return_value='box-1') as find:
            self.run_frames(8)
            find.assert_called_once()
            self.untouched()
            self.setUp()
            self.idle = RESTING
            with patch.object(self.task, 'find', return_value='box-1'):
                self.run_frames(8)
        self.lease.assert_called_once()
        self.assertEqual(self.hints(), 1)
        sent = [name for name, _, _ in self.native.mock_calls if name.split('.')[0] not in ('on_destroy', 'keys_cleared')]
        self.assertEqual(sent, [])

    def test_nothing_ticked_means_not_looking(self):
        for kinds in ([], module.NEARBY_OPTIONS[1:], None):
            with self.subTest(kinds=kinds), patch.object(self.task._nearby, 'look') as look:
                self.task.config[module.NEARBY_KINDS] = kinds
                self.task.info.clear()
                self.alert.reset_mock()
                self.run_frames(5)
                look.assert_not_called()
                self.assertEqual(self.task.info['状态'], module.NEARBY_PICK)
                self.assertEqual(self.alert.call_count, 1)  # 只说一次
                look.return_value = Answer(reason='没有提示')
                self.task.config[module.NEARBY_KINDS] = [module.NEARBY_CHEST]
                self.run_frames(1)
                self.assertEqual(self.task.info['状态'], module.NEARBY_WATCH)  # 勾上后不再说没勾
        self.untouched()

    def test_puzzles_are_marked_unsupported_and_change_nothing(self):
        chest, *puzzles = module.NEARBY_OPTIONS
        self.assertEqual((chest, len(puzzles)), ('普通宝箱', 2))
        for name in puzzles:
            self.assertIn('未支持', name)
        self.task.config[module.NEARBY_KINDS] = list(module.NEARBY_OPTIONS)
        self.run_frames(20)
        self.assertEqual(self.hints(), 1)
        self.untouched()

    def test_toggling_keeps_the_memory_of_this_visit(self):
        eyes = self.task._nearby
        self.run_frames(8)
        self.task.disable()
        self.task.config[module.NEARBY_KINDS] = []
        self.run_frames(2)
        self.now += 60
        self.task.config[module.NEARBY_KINDS] = [module.NEARBY_CHEST]
        self.task.enable()
        self.run_frames(12)
        self.assertIs(self.task._nearby, eyes)
        self.assertEqual(self.hints(), 1)
        self.assertNotEqual(self.task.info.get('状态'), module.NEARBY_PICK)

    def test_an_important_notice_on_screen_is_not_replaced(self):
        self.alerting.return_value = (('warn', '分辨率不对'),)
        self.run_frames(8)
        self.alert.assert_not_called()
        self.assertEqual(self.task.info['状态'], module.NEARBY_HINT)

    def test_not_looking_when_the_shared_loop_steps_aside(self):
        with patch.object(self.task._nearby, 'look') as look:
            with patch.object(self.task, 'can_run_window', return_value=False):
                self.run_frames(3)
            with patch.object(module.qte, 'unfinished', return_value=True):
                self.run_frames(3)
            with patch.object(module.reconnect, 'is_reconnecting', return_value=True):
                self.run_frames(3)
            look.assert_not_called()
            self.untouched()
            self.f10 = True
            self.run_frames(1)
            look.assert_not_called()
        self.executor.pause.assert_called_once()

    def test_fights_and_unread_prompts_give_no_hint(self):
        with patch('src.daily_flow.modules.exploration.step_scene._fighting', return_value=True):
            self.run_frames(12)
        self.run_frames(12, icon=False)
        self.run_frames(12, shown=False)
        self.assertEqual(self.hints(), 0)
        self.untouched()

    def test_an_empty_street_reads_no_text(self):
        with patch.object(self.eyes, 'ocr') as ocr, patch.object(self.task, 'ocr', create=True) as own:
            self.run_frames(10, shown=False)
        ocr.assert_not_called()
        own.assert_not_called()

    def test_off_by_default_with_nothing_ticked(self):
        fresh = module.NearbyAssist(executor=self.executor, app=None)
        self.assertFalse(fresh.default_config['_enabled'])
        self.assertEqual(fresh.default_config[module.NEARBY_KINDS], [])
        self.assertEqual(common(fresh), [module.NEARBY_KINDS])
        self.assertIs(fresh._nearby.task, fresh)
        self.assertIs(type(fresh).run, module.Assist.run)
        self.assertEqual(fresh.sure, 1)
        self.assertTrue(0 < fresh.trigger_interval < 1)  # 相隔超过 1 秒就数不满
        self.assertEqual(task_registry.definition(fresh).group, task_registry.LIVE)
        self.assertNotIsInstance(fresh, module.FightAssist)  # 不和自动战斗、打轴抢开关


if __name__ == '__main__':
    unittest.main()
