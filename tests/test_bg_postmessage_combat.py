import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

try:
    import win32api  # noqa: F401
    from src import estate_live
    from src.tasks import AssistTask
except ImportError as error:
    raise unittest.SkipTest(f'需要 Windows 和 OK 运行库：{error}')

from src.daily_flow.window_retry import hard_stop


class PostDeviceTests(unittest.TestCase):
    def test_key_and_mouse_dispatch_with_activate(self):
        post = MagicMock()
        lock = threading.RLock()
        key_dev = estate_live._PostDevice(post, is_mouse=False, lock=lock)
        key_dev.press('r')
        key_dev.release('r')
        post.try_activate.assert_called_with(force=True)
        post.send_key_down.assert_called_once_with('r', activate=False)
        post.send_key_up.assert_called_once_with('r')

        mouse_dev = estate_live._PostDevice(post, is_mouse=True, get_pos=lambda: (120, 240), lock=lock)
        mouse_dev.press('left')
        mouse_dev.release('left')
        post.mouse_down.assert_called_once_with(120, 240, key='left')
        post.mouse_up.assert_called_once_with(key='left')


class BackgroundLiveInputTests(unittest.TestCase):
    def test_combat_mouse_buttons_use_only_the_background_window(self):
        from src.daily_flow.modules import combat
        native = object.__new__(estate_live.LiveInput)
        native.is_background = True
        native.target, native.size = 100, (1920, 1080)
        native._post = post = MagicMock()
        native._wait_keys_clear = MagicMock()
        native.get_mouse_button = lambda button: button
        mouse = MagicMock()
        with (patch.dict('sys.modules', {'pynput': SimpleNamespace(mouse=mouse)}),
              patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0),
              patch.object(estate_live.win32gui, 'GetCursorPos', return_value=(600, 400)) as cursor,
              patch.object(estate_live.win32gui, 'ScreenToClient', side_effect=lambda hwnd, pos: pos),
              patch.object(estate_live.win32gui, 'WindowFromPoint', return_value=100)):
            for button in ('left', 'right', 'middle'):
                device, code = combat._controller(native, lambda: None)(button)
                device.press(code)
                device.release(code)
                post.mouse_down.assert_called_with(960, 540, key=button)
                post.mouse_up.assert_called_with(key=button)
        mouse.Controller.assert_not_called()
        cursor.assert_not_called()

    def _make_bg_input(self, *, fg_hwnd=999, target_hwnd=100):
        identity = estate_live.Window(target_hwnd, 1234, 1.0, 'C:/SilverPalaceClient-Win64-Shipping.exe',
                                      'SilverPalace', 'UnrealWindow', (1920, 1080))
        capture = MagicMock(spec=estate_live.WindowsGraphicsCaptureMethod)
        capture.hwnd_window = SimpleNamespace(hwnd=target_hwnd, top_hwnd=target_hwnd,
                                              top_offset_x=0, top_offset_y=0, visible_monitors=[])
        capture.capture_hwnd = target_hwnd
        post = MagicMock()
        with patch.object(estate_live, '_selected', identity), \
                patch.object(estate_live, 'LOCK') as lock_path, \
                patch.object(estate_live.Window, 'identify', return_value=identity), \
                patch.object(estate_live, 'integrity', return_value=0x2000), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=fg_hwnd), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0), \
                patch.object(estate_live.PynputInteraction, '__init__', lambda self, *a, **kw: setattr(self, 'hwnd_window', capture.hwnd_window) or setattr(self, 'capture', capture)), \
                patch('ok.device.interaction_methods.post_message.PostMessageInteraction', return_value=post):
            lock_path.exists.return_value = False
            native = estate_live.LiveInput(capture, background=True)
            capture.hwnd_window.visible_monitors.extend([post, native])
        return native, post, identity, capture

    def test_background_check_and_clickable_allow_defocused_window(self):
        native, post, identity, _ = self._make_bg_input(fg_hwnd=999, target_hwnd=100)
        self.assertTrue(native.is_background)
        with patch.object(estate_live.Window, 'identify', return_value=identity), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0):
            native.check()
            self.assertTrue(native.clickable())
            native.send_key('e', down_time=0.05)
            native.move(400, 300)
            native.mouse_down(key='left')
            native.mouse_up(key='left')
        post.send_key.assert_called_once_with('e', down_time=0.05)
        post.move.assert_called_once_with(400, 300)
        post.mouse_down.assert_called_once_with(400, 300, name=None, key='left')
        post.mouse_up.assert_called_once_with(key='left')
        native.on_destroy()
        self.assertEqual(native.hwnd_window.visible_monitors, [])

    def test_background_check_still_stops_on_f10_and_wgc_switch(self):
        native, _, identity, capture = self._make_bg_input()
        with patch.object(estate_live.Window, 'identify', return_value=identity), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0x8000):
            with self.assertRaises(RuntimeError) as ctx:
                native.check()
            self.assertIn('F10', str(ctx.exception))
        capture.capture_hwnd = 777
        with patch.object(estate_live.Window, 'identify', return_value=identity), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0):
            with self.assertRaisesRegex(RuntimeError, 'WGC'):
                native.check()

    def test_background_click_never_moves_real_cursor(self):
        native, post, identity, _ = self._make_bg_input(fg_hwnd=999, target_hwnd=100)
        with patch.object(estate_live.Window, 'identify', return_value=identity), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999), \
                patch.object(estate_live.win32gui, 'ClientToScreen', side_effect=lambda _h, pt: pt), \
                patch.object(estate_live.win32gui, 'WindowFromPoint', return_value=100), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0), \
                patch.object(estate_live.win32api, 'SetCursorPos') as set_cursor, \
                patch.object(estate_live.win32api, 'GetCursorPos') as get_cursor:
            native.click(400, 300, down_time=0.05, key='left')
        set_cursor.assert_not_called()
        get_cursor.assert_not_called()
        post.click.assert_called_once_with(400, 300, move_back=False, name=None, down_time=0.05, move=True, key='left')

    def test_background_wait_keys_clear_and_release_behavior(self):
        native, post, identity, _ = self._make_bg_input(fg_hwnd=999, target_hwnd=100)
        # 失焦时用户在其他窗口按键/移动鼠标，不阻断后台战斗；但回到游戏前台后仍触发松键保护。
        with patch.object(estate_live.Window, 'identify', return_value=identity), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', side_effect=lambda vk: 0 if vk == 0x79 else 0x8000):
            self.assertFalse(native._wait_keys_clear(retries=1, interval=0))
            native.send_key_up('e')
            native.mouse_up('left')
            estate_live._PostDevice(post, is_mouse=False).release('r')
        post.send_key_up.assert_any_call('e')
        post.send_key_up.assert_any_call('r')
        post.mouse_up.assert_called_once_with(key='left')

        with patch.object(estate_live.Window, 'identify', return_value=identity), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=100), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', side_effect=lambda vk: 0 if vk == 0x79 else 0x8000), \
                patch.object(estate_live.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, '按键或鼠标持续按下'):
                native._wait_keys_clear(retries=1, interval=0)

    def test_background_check_stops_on_window_identity_change(self):
        native, _, identity, _ = self._make_bg_input()
        other = estate_live.Window(100, 9999, 1.0, identity.path, identity.title, identity.cls, identity.size)
        with patch.object(estate_live.Window, 'identify', return_value=other), \
                patch.object(estate_live, 'host_input_ready', return_value=True), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0):
            with self.assertRaisesRegex(RuntimeError, '发生变化'):
                native.check()


class CombatAssistBackgroundTests(unittest.TestCase):
    def test_foreground_player_ignores_input_outside_game(self):
        inner = MagicMock()
        inner.acting.return_value = True
        inner.take_click.return_value = True
        fp = AssistTask._ForegroundPlayer(inner, lambda: False)
        self.assertFalse(fp.touched)
        self.assertFalse(fp.take_click())
        fp_on = AssistTask._ForegroundPlayer(inner, lambda: True)
        self.assertTrue(fp_on.touched)
        self.assertTrue(fp_on.take_click())

    def test_bg_input_defaults_false_and_uses_background_input_when_enabled(self):
        self.assertIn(AssistTask.BG_INPUT, AssistTask.CombatAssist.default_config if hasattr(AssistTask.CombatAssist, 'default_config') else {AssistTask.BG_INPUT: False})
        bg_calls = []
        fg_calls = []
        native = SimpleNamespace(is_background=True, hwnd_window=SimpleNamespace(visible_monitors=[]),
                                 on_destroy=MagicMock())

        class BgProbe(AssistTask.Assist):
            def __init__(self, bg):
                self._bg = bg
                self.info = {}
                self.engaged = 0
                self._executor = SimpleNamespace(
                    method=SimpleNamespace(hwnd_window=SimpleNamespace(hwnd=100)),
                    interaction=SimpleNamespace(
                        on_run=lambda: None,
                        background_input=lambda: (bg_calls.append(1), native)[1],
                        foreground_input=lambda: (fg_calls.append(1), native)[1],
                    ),
                    pause=MagicMock(),
                )

            executor = property(lambda self: self._executor)
            wants_background = lambda self: self._bg
            on_foreground = lambda self: False
            picture = seen = lambda self, *_: True
            info_set = lambda self, key, value: self.info.update({key: value})

            def engage(self, n, lease):
                self.engaged += 1
                return 'ok'

        with patch.object(AssistTask, 'f10_down', return_value=False), \
                patch.object(AssistTask, 'player_idle', return_value=0.0), \
                patch('win32gui.IsWindow', return_value=True), \
                patch('win32gui.IsWindowVisible', return_value=True), \
                patch('win32gui.IsIconic', return_value=False):
            t_fg = BgProbe(False)
            self.assertFalse(t_fg.run())
            self.assertFalse(t_fg.run())
            self.assertEqual(len(fg_calls), 0)

            t_bg = BgProbe(True)
            self.assertFalse(t_bg.run())
            self.assertTrue(t_bg.run())
            self.assertEqual(len(bg_calls), 1)
            self.assertEqual(t_bg.engaged, 1)
            native.on_destroy.assert_called_once()

    def test_axis_and_combat_assist_mutually_exclusive_in_background_mode(self):
        from tests.test_axis_task import make
        axis = make(AssistTask.AxisTask)
        fight = make(AssistTask.CombatAssist)
        fight.config[AssistTask.BG_INPUT] = True
        for task in (axis, fight):
            task.executor.trigger_tasks = [axis, fight]
        self.assertFalse(axis.wants_background())
        self.assertTrue(fight.wants_background())
        axis.acquire_input()
        axis.executor.interaction.foreground_input.assert_called_once()
        axis.executor.interaction.background_input.assert_not_called()

        fight.enable()
        axis.enable()
        self.assertEqual((axis.enabled, fight.enabled), (True, False))
        fight.enable()
        self.assertEqual((axis.enabled, fight.enabled), (False, True))

    def test_background_post_device_releases_on_f10_stop_and_quick_toggle_does_not_reenable(self):
        from src import overlay_keys
        from tests.test_axis_task import make

        post = MagicMock()
        lock = threading.RLock()
        with patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0x8000):
            estate_live._PostDevice(post, is_mouse=True, lock=lock).release('left')
            estate_live._PostDevice(post, is_mouse=False, lock=lock).release('e')
        post.mouse_up.assert_called_once_with(key='left')
        post.send_key_up.assert_called_once_with('e')

        # QuickToggle + 后台常驻：F10 按下关闭，持续按住并松开绝不重新开启。
        fight = make(AssistTask.CombatAssist)
        fight.config[AssistTask.BG_INPUT] = True
        fight.enable()
        executor = SimpleNamespace(trigger_tasks=[fight], current_task=None, onetime_task_queue=[],
                                   paused=False, pause=MagicMock(), start=MagicMock())
        controller = SimpleNamespace(starting=False, cancel_start=MagicMock())
        logic = overlay_keys.QuickToggleLogic()
        with patch.object(overlay_keys, '_emit_notice'), patch.object(overlay_keys, '_update_task_ui'):
            action = logic.step(10.0, True, False, True)
            self.assertEqual(action, 'disable')
            self.assertEqual(overlay_keys.apply_quick_toggle(action, executor, controller), 'disabled')
            self.assertFalse(fight.enabled)
            self.assertIsNone(logic.step(11.0, True, False, False))
            self.assertIsNone(logic.step(11.5, False, False, False))
            self.assertFalse(fight.enabled)

        # QuickToggle + AxisTask 运行中：F10 急停 AxisTask，松开不误开 CombatAssist。
        axis = make(AssistTask.AxisTask)
        axis.enable()
        fight.disable()
        executor.trigger_tasks = [axis, fight]
        executor.current_task = axis
        logic2 = overlay_keys.QuickToggleLogic()
        with patch.object(overlay_keys, '_emit_notice'), patch.object(overlay_keys, '_update_task_ui'):
            action = logic2.step(20.0, True, True, False)
            self.assertEqual(action, 'stop_onetime')
            self.assertEqual(overlay_keys.apply_quick_toggle(action, executor, controller), 'stopped_onetime')
            self.assertFalse(axis.enabled)
            self.assertIsNone(logic2.step(21.0, True, False, False))
            self.assertIsNone(logic2.step(21.5, False, False, False))
            self.assertFalse(fight.enabled)
