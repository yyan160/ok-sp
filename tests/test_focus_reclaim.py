import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

try:
    import pywintypes
    import win32api  # noqa: F401
    from src import estate_live
except ImportError as error:
    raise unittest.SkipTest(f'需要 Windows 和 OK 运行库：{error}')


from src.daily_flow.window_retry import INTERRUPTIONS, WindowRetry, WindowTemporarilyBlocked


class FocusReclaimTests(unittest.TestCase):
    def setUp(self):
        INTERRUPTIONS.clear()
        self.addCleanup(INTERRUPTIONS.clear)

    def _make_stub(self, target=100):
        obj = object.__new__(estate_live.LiveInput)
        obj.target = target
        obj.size = (1920, 1080)
        obj.point = None
        obj._click_tol = 4
        obj.capture = SimpleNamespace(capture_hwnd=target, get_abs_cords=lambda x, y: (x, y))
        obj.hwnd_window = SimpleNamespace(hwnd=target, top_hwnd=target, top_offset_x=0, top_offset_y=0)
        obj._check_binding = MagicMock()
        obj.move = MagicMock()
        return obj

    def test_default_disabled_preserves_upstream_blocked_behavior(self):
        obj = self._make_stub()
        with patch.object(estate_live, '_reclaim_enabled', return_value=False), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0), \
                patch('src.game_start.focus_window') as focus:
            with self.assertRaises(WindowTemporarilyBlocked):
                obj.check()
        focus.assert_not_called()

    def test_enabled_reclaims_transient_defocus_but_still_uses_window_retry(self):
        obj = self._make_stub()
        state = {'fg': 999}

        def focus_fn(hwnd):
            state['fg'] = hwnd
            return True

        task = SimpleNamespace(info_set=MagicMock(), sleep=MagicMock())
        retry = WindowRetry(task)
        attempts = {'n': 0}

        def read_step():
            attempts['n'] += 1
            obj.check()
            return 'fresh_frame'

        with patch.object(estate_live, '_reclaim_enabled', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', side_effect=lambda: state['fg']), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0), \
                patch('src.game_start.focus_window', side_effect=focus_fn) as focus:
            # 直接调用 check() 时不阻塞拉回，仅抛出带回调的 blocked。
            with self.assertRaises(WindowTemporarilyBlocked):
                obj.check()
            focus.assert_not_called()
            # 经 WindowRetry.read() 恢复时才在 pause() 中拉回并 sleep(2.)，再取新帧核对。
            self.assertEqual(retry.read(read_step), 'fresh_frame')
        focus.assert_called_once_with(100)
        self.assertEqual(state['fg'], 100)
        self.assertEqual(attempts['n'], 2)
        task.sleep.assert_called_once_with(2.)

    def test_manual_key_still_hard_stops_without_reclaiming(self):
        obj = self._make_stub()
        with patch.object(estate_live, '_reclaim_enabled', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', side_effect=lambda vk: 0x8000 if vk == 18 else 0), \
                patch('src.game_start.focus_window') as focus:
            with self.assertRaisesRegex(RuntimeError, '手动按键或鼠标'):
                obj.check()
        focus.assert_not_called()

    def test_clickable_keeps_cursor_drift_hard_stop_even_when_reclaim_enabled(self):
        obj = self._make_stub()
        obj.point = (500, 500)
        with patch.object(estate_live, '_reclaim_enabled', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=100), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0), \
                patch.object(estate_live.win32gui, 'ClientToScreen', side_effect=lambda _h, pt: pt), \
                patch.object(estate_live.win32gui, 'GetCursorPos', return_value=(520, 520)):
            with self.assertRaisesRegex(RuntimeError, '光标偏移'):
                obj.clickable()
        obj.move.assert_not_called()

    def test_clickable_occlusion_reclaims_and_still_raises_blocked(self):
        obj = self._make_stub()
        obj.point = (500, 500)
        events = []
        obj._reclaim_foreground = MagicMock(side_effect=lambda **kw: (events.append(('reclaim', kw)), True)[1])
        task = SimpleNamespace(info_set=MagicMock(), sleep=lambda s: events.append(('sleep', s)))
        with patch.object(estate_live, '_reclaim_enabled', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=100), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0), \
                patch.object(estate_live.win32gui, 'ClientToScreen', side_effect=lambda _h, pt: pt), \
                patch.object(estate_live.win32gui, 'GetCursorPos', return_value=(500, 500)), \
                patch.object(estate_live.win32gui, 'WindowFromPoint', return_value=999):
            with self.assertRaises(WindowTemporarilyBlocked) as ctx:
                obj.clickable()
            obj._reclaim_foreground.assert_not_called()
            WindowRetry(task).pause(ctx.exception)
        obj._reclaim_foreground.assert_called_once_with(force_top=True)
        self.assertEqual(events, [('reclaim', {'force_top': True}), ('sleep', 2.)])

    def test_wait_initial_foreground_delegates_fallback_to_game_start_focus_window(self):
        obj = self._make_stub()
        state = {'fg': 999}

        def set_fg(_hwnd):
            raise pywintypes.error(0, 'SetForegroundWindow', 'denied')

        def focus_fn(hwnd):
            state['fg'] = hwnd
            return True

        with patch.object(estate_live.win32gui, 'GetForegroundWindow', side_effect=lambda: state['fg']), \
                patch.object(estate_live.win32gui, 'SetForegroundWindow', side_effect=set_fg), \
                patch('src.game_start.focus_window', side_effect=focus_fn) as focus:
            obj._wait_initial_foreground()
        focus.assert_called_once_with(100)
        self.assertEqual(state['fg'], 100)

    def test_f10_priority_hard_stops_without_reclaiming_focus(self):
        obj = object.__new__(estate_live.LiveInput)
        obj.target = 100
        obj.size = (1920, 1080)
        obj.identity = None
        obj.point = None
        obj.hwnd_window = SimpleNamespace(hwnd=100, top_hwnd=100, top_offset_x=0, top_offset_y=0)
        obj.capture = SimpleNamespace(capture_hwnd=100)
        obj.check_window = MagicMock()
        with patch.object(estate_live, '_reclaim_enabled', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', side_effect=lambda vk: 0x8000 if vk == 0x79 else 0), \
                patch('src.game_start.focus_window') as focus:
            with self.assertRaisesRegex(RuntimeError, 'F10'):
                obj.check()
        focus.assert_not_called()

    def test_main_default_config_keeps_both_experimental_switches_off(self):
        import ast
        from pathlib import Path
        tree = ast.parse(Path('main.py').read_text(encoding='utf8'))
        defaults = None
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'ConfigOption':
                for kw in node.keywords:
                    if kw.arg == 'default':
                        defaults = ast.literal_eval(kw.value)
        self.assertIsInstance(defaults, dict)
        self.assertIs(defaults.get('F10 快捷开关常驻战斗'), False)
        self.assertIs(defaults.get('失焦自动抢回焦点'), False)

    def test_held_key_releases_before_reclaim_and_two_second_wait(self):
        from src.daily_flow.key_runtime import hold_keys
        obj = self._make_stub()
        events = []
        state = {'fg': 100, 'guards': 0}

        control = SimpleNamespace(
            press=lambda _code: events.append('press'),
            release=lambda _code: events.append('release'),
        )

        def guard():
            state['guards'] += 1
            if state['guards'] == 2:
                state['fg'] = 999
            obj.check()

        def focus_fn(hwnd):
            events.append('reclaim')
            state['fg'] = hwnd
            return True

        task = SimpleNamespace(info_set=MagicMock(), sleep=lambda s: events.append(f'sleep:{s:g}'))
        retry = WindowRetry(task)

        with patch.object(estate_live, '_reclaim_enabled', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', side_effect=lambda: state['fg']), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0), \
                patch('src.game_start.focus_window', side_effect=focus_fn):
            try:
                hold_keys(lambda _k: (control, 'w'), ('w',), 1.0, guard, release_when=lambda: False)
                self.fail('expected WindowTemporarilyBlocked')
            except WindowTemporarilyBlocked as error:
                retry.pause(error)
                # 恢复后重新校验不抛异常
                obj.check()

        self.assertEqual(events[:4], ['press', 'release', 'reclaim', 'sleep:2'])

    def test_attack_hold_releases_before_wait_until_ready_reclaims(self):
        from src.daily_flow.window_retry import wait_until_ready
        obj = self._make_stub()
        events = []
        state = {'fg': 999, 'now': 0.0}

        def focus_fn(hwnd):
            events.append('reclaim')
            state['fg'] = hwnd
            return True

        def check():
            events.append('check')

        def sleep(dt):
            events.append(('sleep', dt))
            state['now'] += dt

        with patch.object(estate_live, '_reclaim_enabled', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', side_effect=lambda: state['fg']), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0), \
                patch('src.game_start.focus_window', side_effect=focus_fn):
            events.append('press')
            try:
                obj.check()
                self.fail('expected WindowTemporarilyBlocked')
            except WindowTemporarilyBlocked:
                pass
            finally:
                events.append('release')
            self.assertNotIn('reclaim', events)
            ready = wait_until_ready(
                lambda: None if state['fg'] == 100 else 'not foreground',
                check=check, sleep=sleep, clock=lambda: state['now'], timeout=10.0, stable=2.0,
            )

        self.assertTrue(ready)
        self.assertEqual(events[:4], ['press', 'release', 'check', 'reclaim'])
        self.assertGreaterEqual(state['now'], 2.0)

    def test_background_mode_skips_reclaim_and_f10_stops_both_modes(self):
        obj_bg = self._make_stub()
        obj_bg.is_background = True
        obj_bg.point = (500, 500)
        with patch.object(estate_live, '_reclaim_enabled', return_value=True), \
                patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999), \
                patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0), \
                patch('src.game_start.focus_window') as focus:
            obj_bg.check()
            self.assertTrue(obj_bg.clickable())
            self.assertIsNone(INTERRUPTIONS.reclaim)
        focus.assert_not_called()

        for mode in (True, False):
            obj = object.__new__(estate_live.LiveInput)
            obj.target = 100
            obj.size = (1920, 1080)
            obj.is_background = mode
            obj.identity = None
            obj.point = None
            obj.hwnd_window = SimpleNamespace(hwnd=100, top_hwnd=100, top_offset_x=0, top_offset_y=0)
            obj.capture = SimpleNamespace(capture_hwnd=100)
            obj.check_window = MagicMock()
            with patch.object(estate_live, '_reclaim_enabled', return_value=True), \
                    patch.object(estate_live.win32gui, 'GetForegroundWindow', return_value=999), \
                    patch.object(estate_live.win32api, 'GetAsyncKeyState', side_effect=lambda vk: 0x8000 if vk == 0x79 else 0), \
                    patch('src.game_start.focus_window') as focus:
                with self.assertRaisesRegex(RuntimeError, 'F10'):
                    obj.check()
                self.assertIsNone(INTERRUPTIONS.reclaim)
            focus.assert_not_called()
