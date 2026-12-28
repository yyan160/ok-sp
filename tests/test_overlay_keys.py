import unittest

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src import overlay_keys
from src.overlay_keys import Hotkeys, KeyLogic, QuickToggleLogic, apply_quick_toggle


class KeyLogicTests(unittest.TestCase):
    def play(self, *steps):
        """(持续秒数, F10, F8, 正在运行, 前台有效)，每 0.05 秒一步。"""
        logic, now, found = KeyLogic(), 100., []
        for seconds, *state in steps:
            for _ in range(round(seconds/.05)):
                now += .05
                action = logic.step(now, *state)
                if action:
                    found.append(action)
        return found

    def test_hold_starts_once_after_release(self):
        self.assertEqual(self.play((1, 1, 0, 0, 1)), [])  # 还按着：不启动，否则任务会立刻被 F10 停掉
        self.assertEqual(self.play((1, 1, 0, 0, 1), (1, 0, 0, 0, 1)), ['start'])

    def test_tap_or_background_does_nothing(self):
        self.assertEqual(self.play((.2, 1, 0, 0, 1), (1, 0, 0, 0, 1)), [])
        self.assertEqual(self.play((1, 1, 1, 0, 0), (1, 0, 0, 0, 0)), [])

    def test_stopping_does_not_start_again(self):
        self.assertEqual(self.play((1, 0, 0, 1, 1), (.3, 1, 0, 1, 1), (2, 1, 0, 0, 1), (1, 0, 0, 0, 1)), ['stop'])
        # 任务自己刚好结束时才按下
        self.assertEqual(self.play((1, 0, 0, 1, 1), (.3, 0, 0, 0, 1), (1, 1, 0, 0, 1), (1, 0, 0, 0, 1)), [])

    def test_f8_toggles_once_per_press(self):
        self.assertEqual(self.play((1, 0, 1, 1, 1), (.2, 0, 0, 1, 1), (.2, 0, 1, 0, 1)), ['toggle', 'toggle'])


class QuickToggleLogicTests(unittest.TestCase):
    def run_seq(self, logic, events):
        out = []
        for now, f10, busy, assist_enabled in events:
            act = logic.step(now, f10, busy, assist_enabled)
            if act is not None:
                out.append((now, act))
        return out

    def test_idle_press_enables_only_after_release(self):
        logic = QuickToggleLogic()
        self.assertEqual(self.run_seq(logic, [
            (10.0, True, False, False),
            (10.2, True, False, False),
            (10.8, True, False, False),
        ]), [])
        self.assertEqual(self.run_seq(logic, [
            (10.9, False, False, False),
        ]), [(10.9, 'enable')])
        # 防抖窗口内再次按下并松开不重复开启
        self.assertEqual(self.run_seq(logic, [
            (11.0, True, False, False),
            (11.1, False, False, False),
        ]), [])

    def test_active_combat_short_and_long_press_disable_without_reenable(self):
        for hold in (0.1, 1.5):
            with self.subTest(hold=hold):
                logic = QuickToggleLogic()
                events = [
                    (10.0, True, False, True),
                    (10.0 + hold, True, False, False),
                    (10.1 + hold, False, False, False),
                    # 紧接着在 SETTLE 内再按一次也不得误开启
                    (10.5 + hold, True, False, False),
                    (10.6 + hold, False, False, False),
                ]
                self.assertEqual(self.run_seq(logic, events), [(10.0, 'disable')])
                # 过 SETTLE 后再完整按下松开才开启
                self.assertEqual(self.run_seq(logic, [
                    (12.0 + hold, True, False, False),
                    (12.1 + hold, False, False, False),
                ]), [(12.1 + hold, 'enable')])

    def test_onetime_busy_short_and_long_press_stop_and_never_enable(self):
        for hold in (0.1, 1.5):
            with self.subTest(hold=hold):
                logic = QuickToggleLogic()
                events = [
                    (20.0, True, True, False),
                    (20.0 + hold, True, False, False),
                    (20.1 + hold, False, False, False),
                ]
                self.assertEqual(self.run_seq(logic, events), [(20.0, 'stop_onetime')])

    def test_task_appearing_while_f10_held_switches_to_stop_and_cancels_enable(self):
        logic = QuickToggleLogic()
        events = [
            (30.0, True, False, False),   # armed
            (30.1, True, True, False),    # task started / queued while still held
            (30.3, True, False, False),
            (30.4, False, False, False),
        ]
        self.assertEqual(self.run_seq(logic, events), [(30.1, 'stop_onetime')])


class ToggleCombatAssistTests(unittest.TestCase):
    def _make_trigger(self, enabled=False):
        t = type('CombatAssist', (), {})()
        t.enabled = enabled
        t.name = '自动战斗（常驻）'
        t.live_assist = True
        t.enable = lambda: setattr(t, 'enabled', True)
        t.disable = lambda: setattr(t, 'enabled', False)
        t.info_set = MagicMock()
        return t

    def test_apply_enable_wakes_executor_and_rechecks_busy(self):
        trigger = self._make_trigger(False)
        executor = SimpleNamespace(current_task=None, trigger_tasks=[trigger],
                                   onetime_task_queue=[], paused=True,
                                   start=MagicMock(), start_controller=None)
        with patch.object(overlay_keys, '_emit_notice'), patch.object(overlay_keys, '_update_task_ui'):
            self.assertEqual(apply_quick_toggle('enable', executor), 'enabled')
            self.assertTrue(trigger.enabled)
            self.assertFalse(hasattr(trigger, '_hotkey_grace_until'))
            executor.start.assert_called_once()
            self.assertEqual(apply_quick_toggle('disable', executor), 'disabled')
            self.assertFalse(trigger.enabled)

        # 竞态：松开后执行器刚好有排队任务时放弃开启
        queued = SimpleNamespace(name='自动历练', enabled=True, disable=MagicMock())
        executor_busy = SimpleNamespace(current_task=None, trigger_tasks=[trigger],
                                        onetime_task_queue=[queued], paused=False,
                                        start=MagicMock(), start_controller=None)
        with patch.object(overlay_keys, '_emit_notice'), patch.object(overlay_keys, '_update_task_ui'):
            self.assertEqual(apply_quick_toggle('enable', executor_busy), 'skipped_busy')
        self.assertFalse(trigger.enabled)

    def test_stops_running_queued_and_starting_onetime_without_enabling(self):
        trigger = self._make_trigger(False)
        current = SimpleNamespace(name='一键日常', enabled=True, disable=MagicMock())
        queued = SimpleNamespace(name='自动历练', enabled=True, disable=MagicMock())
        controller = SimpleNamespace(starting=True, cancel_start=MagicMock())
        executor = SimpleNamespace(current_task=current, trigger_tasks=[trigger],
                                   onetime_task_queue=[queued], paused=False,
                                   pause=MagicMock(), start_controller=controller)
        with patch.object(overlay_keys, '_emit_notice'), patch.object(overlay_keys, '_update_task_ui'):
            self.assertEqual(apply_quick_toggle('stop_onetime', executor), 'stopped_onetime')
        current.disable.assert_called_once()
        queued.disable.assert_called_once()
        controller.cancel_start.assert_called_once()
        self.assertFalse(trigger.enabled)

    def test_poll_entry_edge_toggle_and_modifier_cancel(self):
        try:
            import win32api  # noqa: F401
            import win32con  # noqa: F401
        except ImportError as error:
            self.skipTest(f'需要 Windows 运行库：{error}')
        trigger = self._make_trigger(False)
        executor = SimpleNamespace(current_task=None, trigger_tasks=[trigger],
                                   onetime_task_queue=[], paused=True,
                                   start=MagicMock(), pause=MagicMock())
        controller = SimpleNamespace(starting=False, cancel_start=MagicMock())
        fake_og = SimpleNamespace(executor=executor, app=SimpleNamespace(start_controller=controller))
        hotkeys = Hotkeys(MagicMock(), lambda: False)
        clock = {'t': 100.0}
        keys = set()

        def async_key(vk):
            return 0x8000 if vk in keys else 0

        with patch.dict('sys.modules', {'ok': SimpleNamespace(og=fake_og)}), \
                patch.object(overlay_keys, 'quick_toggle_enabled', return_value=True), \
                patch.object(overlay_keys, '_dispatch_quick_toggle',
                             side_effect=lambda act, ex, sc: apply_quick_toggle(act, ex, sc)), \
                patch.object(overlay_keys, '_emit_notice'), \
                patch.object(overlay_keys, '_update_task_ui'), \
                patch.object(overlay_keys.time, 'monotonic', side_effect=lambda: clock['t']), \
                patch('win32api.GetAsyncKeyState', side_effect=async_key):
            # 1) 空闲按下时不得开启，松开后才开启（此时 F10 已松开）
            keys.add(overlay_keys.F10)
            hotkeys.poll(lambda: True)
            self.assertFalse(trigger.enabled)
            clock['t'] += 0.1
            keys.discard(overlay_keys.F10)
            hotkeys.poll(lambda: True)
            self.assertTrue(trigger.enabled)
            executor.start.assert_called_once()

            # 2) 修饰键取消开启意图
            trigger.enabled = False
            clock['t'] += 2.0
            keys.add(overlay_keys.F10)
            hotkeys.poll(lambda: True)
            keys.add(win32con.VK_CONTROL)
            hotkeys.poll(lambda: True)
            keys.clear()
            hotkeys.poll(lambda: True)
            self.assertFalse(trigger.enabled)

            # 3) 启动等待 / 排队时急停优先，松开后不开启
            controller.starting = True
            clock['t'] += 2.0
            keys.add(overlay_keys.F10)
            hotkeys.poll(lambda: True)
            controller.cancel_start.assert_called_once()
            controller.starting = False
            clock['t'] += 0.2
            keys.discard(overlay_keys.F10)
            hotkeys.poll(lambda: True)
            self.assertFalse(trigger.enabled)

    def test_poll_disabled_preserves_upstream_behavior(self):
        try:
            import win32api  # noqa: F401
        except ImportError as error:
            self.skipTest(f'需要 Windows 运行库：{error}')
        hotkeys = Hotkeys(MagicMock(), lambda: False)
        hotkeys.quick_logic.mode = 'arm_enable'
        with patch.object(overlay_keys, 'quick_toggle_enabled', return_value=False), \
                patch.object(overlay_keys, 'running_task', return_value=None), \
                patch.object(overlay_keys, 'assisting', return_value=False), \
                patch.object(overlay_keys, '_dispatch_quick_toggle') as dispatch, \
                patch('win32api.GetAsyncKeyState', return_value=0):
            hotkeys.poll(lambda: True)
        self.assertIsNone(hotkeys.quick_logic.mode)
        dispatch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
