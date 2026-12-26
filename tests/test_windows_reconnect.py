"""以两个模拟窗口复现客户端重启，不连接真实桌面设备。"""
from dataclasses import replace
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

if sys.platform == 'win32':
    try:
        from src import estate_live as live
        from src import windows
        from ok import og
    except ImportError:
        live = None
else:
    live = None


@unittest.skipIf(live is None, '需要 Windows OK 运行库')
class ReconnectTests(unittest.TestCase):
    def setUp(self):
        old = live.Window(10, 101, 1., 'C:\\Game\\'+live.GAME_EXE, 'SilverPalace  ', live.GAME_CLASS, (1920,1080))
        self.old = old
        self.current = replace(old, hwnd=20, pid=202, started=2.)
        self.win = SimpleNamespace(hwnd=20,top_hwnd=20,top_offset_x=0,top_offset_y=0)
        self.capture = SimpleNamespace(hwnd_window=self.win, capture_hwnd=20)
        self.candidates = [(20, old.title, live.GAME_EXE, old.path)]
        self.enterContext(patch.object(live,'_selected',old))
        self.enterContext(patch.object(windows.win32_window, 'find_all_visible_windows',return_value=self.candidates))
        self.enterContext(patch.object(live.win32gui, 'GetClassName',return_value=old.cls))
        self.enterContext(patch.object(live.win32process, 'GetWindowThreadProcessId',return_value=(1,202)))
        self.enterContext(patch.object(live.Window, 'identify',return_value=self.current))

    def simulate_focus(self, foreground):
        self.now = 0.
        self.win.visible_monitors = []
        def initialize(driver, capture, window, keep_on_top):
            self.assertFalse(keep_on_top)
            driver.capture, driver.hwnd_window = capture, window
            window.visible_monitors.append(driver)
        def wait(seconds):
            self.now += seconds
            self.assertLess(self.now, 1.6)
        self.enterContext(patch.object(live, 'WindowsGraphicsCaptureMethod', SimpleNamespace))
        self.enterContext(patch.object(live.PynputInteraction, '__init__', initialize))
        self.enterContext(patch.object(live, 'integrity', return_value=0))
        self.enterContext(patch.object(live, 'LOCK', SimpleNamespace(exists=lambda: False)))
        self.enterContext(patch.object(live, 'time', SimpleNamespace(monotonic=lambda: self.now, sleep=wait)))
        self.enterContext(patch.object(live.win32gui, 'GetForegroundWindow', side_effect=foreground))
        self.activate = self.enterContext(patch.object(live.win32gui, 'SetForegroundWindow'))
        self.key = self.enterContext(patch.object(live.win32api, 'GetAsyncKeyState', return_value=0))

    def test_slow_or_flickering_focus_only_requested_once(self):
        self.simulate_focus(lambda: 20 if .2 <= self.now < .25 or self.now >= .65 else 7)
        driver = live.LiveInput(self.capture, refresh=True)
        self.activate.assert_called_once_with(20)
        self.assertGreaterEqual(self.now, .75)
        self.assertLess(self.now, 1.5)
        with patch.object(live.win32gui, 'GetForegroundWindow', return_value=7):
            with self.assertRaisesRegex(RuntimeError, '不在前台'):
                driver.check()
            with self.assertRaisesRegex(RuntimeError, '不在前台'):
                live.LiveInput(self.capture, refresh=False)
        self.activate.assert_called_once_with(20)
        self.assertEqual(self.win.visible_monitors, [driver])

    def test_start_timeout_removes_monitor_and_f10_aborts(self):
        self.simulate_focus(lambda: 7)
        with self.assertRaisesRegex(RuntimeError, '前台超时'):
            live.LiveInput(self.capture, refresh=True)
        self.assertAlmostEqual(self.now, 1.5)
        self.assertFalse(self.win.visible_monitors)
        self.key.return_value = 0x8000
        with self.assertRaisesRegex(RuntimeError, 'F10'):
            live.LiveInput(self.capture, refresh=True)
        self.assertFalse(self.win.visible_monitors)
        self.activate.assert_called_once_with(20)

    def test_active_window_no_request_and_wgc_switch_interrupts_wait(self):
        self.simulate_focus(lambda: 20)
        driver = live.LiveInput(self.capture, refresh=True)
        self.activate.assert_not_called()
        self.assertGreaterEqual(self.now, .1)
        self.key.side_effect = lambda _: setattr(self.capture, 'capture_hwnd', 10) or 0
        with self.assertRaisesRegex(RuntimeError, 'WGC'):
            live.LiveInput(self.capture, refresh=True)
        self.assertEqual(self.win.visible_monitors, [driver])
        self.activate.assert_not_called()

    def test_foreground_refusal_does_not_retry_or_leak(self):
        self.simulate_focus(lambda: 7)
        self.activate.side_effect = live.pywintypes.error(5, 'SetForegroundWindow', 'denied')
        with self.assertRaisesRegex(RuntimeError, 'Windows 未允许'):
            live.LiveInput(self.capture, refresh=True)
        self.activate.assert_called_once_with(20)
        self.assertFalse(self.win.visible_monitors)
        self.assertEqual(self.now, 0.)

    def test_stable_foreground_still_rejects_cursor_drift_or_occlusion(self):
        from src.daily_flow.window_retry import INTERRUPTIONS, WindowTemporarilyBlocked
        self.simulate_focus(lambda: 20)
        driver = live.LiveInput(self.capture, refresh=True)
        driver.point = (100, 100)
        with patch.object(live.win32gui, 'ClientToScreen', return_value=(300, 300)), \
             patch.object(live.win32gui, 'GetCursorPos', side_effect=[(299, 300), (300, 300)]), \
             patch.object(live.win32gui, 'WindowFromPoint', return_value=7):
            # 光标被移动：主动停止，不可恢复。
            INTERRUPTIONS.clear()
            with self.assertRaisesRegex(RuntimeError, '光标偏移') as caught:
                driver.clickable()
            self.assertNotIsInstance(caught.exception, WindowTemporarilyBlocked)
            self.assertIsNotNone(INTERRUPTIONS.hard_stop)
            self.assertFalse(INTERRUPTIONS.resumable())
            # 光标在位但目标被其他窗口挡住：可恢复，并记下被挡位置。
            INTERRUPTIONS.clear()
            with self.assertRaisesRegex(WindowTemporarilyBlocked, '目标被遮挡'):
                driver.clickable()
            self.assertTrue(INTERRUPTIONS.resumable())
            self.assertEqual(INTERRUPTIONS.blocked_point, (100, 100))
        INTERRUPTIONS.clear()
        self.activate.assert_not_called()

    def test_reconnect_only_before_first_module(self):
        adapter = windows.地产前台键鼠(self.capture,self.win)
        with patch.object(og,'executor',SimpleNamespace(is_executor_thread=lambda: True)), \
             patch.object(live,'LiveInput') as create, \
             patch('src.estate_input.EstateInput') as estate:
            adapter.on_run()
            adapter.foreground_input()
            create.assert_called_with(self.capture,refresh=True)
            adapter.estate_input()
            estate.assert_called_with(self.capture,refresh=False)
            self.assertEqual(create.call_count, 1)
        live.refresh_binding(self.capture)
        self.assertEqual(live._selected,self.current)
        driver = SimpleNamespace(identity=self.current,target=20)
        self.win.hwnd = 30
        with self.assertRaises(RuntimeError):
            live.LiveInput.check_window(driver,self.win)

    def test_no_switch_to_other_path_multiple_clients_or_unmatched_wgc(self):
        self.capture.capture_hwnd=10
        with self.assertRaises(RuntimeError):
            live.refresh_binding(self.capture)
        self.capture.capture_hwnd=20
        self.candidates.append(self.candidates[0])
        with self.assertRaises(RuntimeError):
            live.refresh_binding(self.capture)
        self.candidates.pop()
        self.candidates[0]=(20,self.old.title,live.GAME_EXE,'D:\\New\\'+live.GAME_EXE)
        with self.assertRaises(RuntimeError):
            live.refresh_binding(self.capture)
        self.assertEqual(live._selected,self.old)

    def test_lazy_binding_requires_refresh_and_rejects_without(self):
        with patch.object(live, '_selected', None):
            live.refresh_binding(self.capture)
            self.assertEqual(live._selected, self.current)
        with patch.object(live, '_selected', None):
            with self.assertRaisesRegex(RuntimeError, '尚未绑定'):
                live.LiveInput(self.capture, refresh=False)

    def test_new_input_refreshes_missing_capture_and_writes_back(self):
        adapter = windows.地产前台键鼠(None, None)
        fresh = SimpleNamespace(hwnd_window=self.win, capture_hwnd=20)
        with patch.object(og, 'executor', SimpleNamespace(is_executor_thread=lambda: True)), \
             patch.object(windows, 'ensure_capture', return_value=fresh) as ensure, \
             patch.object(live, 'LiveInput') as create:
            adapter.on_run()
            adapter.foreground_input()
        ensure.assert_called_once_with()
        create.assert_called_once_with(fresh, refresh=True)
        self.assertIs(adapter.capture, fresh)
        self.assertIs(adapter.hwnd_window, self.win)

    def test_maybe_auto_connect_refreshes_only_when_idle_and_clears_stale_hwnd(self):
        dm = SimpleNamespace(
            hwnd_window=SimpleNamespace(exists=True, hwnd=20),
            capture_method=None,
            refresh=Mock(),
            config={'selected_hwnd': 12345},
        )
        with patch.object(og, 'device_manager', dm), patch.object(og, 'exit_event', None, create=True), \
             patch.object(windows, '_capture_ready', return_value=False), \
             patch.object(windows, '_task_running', return_value=True), \
             patch.object(windows, '_auto_last_request', 0.), \
             patch.object(windows.win32gui, 'IsWindow', return_value=False):
            windows._maybe_auto_connect()
            dm.refresh.assert_not_called()
            self.assertEqual(dm.config['selected_hwnd'], 12345)
        with patch.object(og, 'device_manager', dm), patch.object(og, 'exit_event', None, create=True), \
             patch.object(windows, '_capture_ready', return_value=False), \
             patch.object(windows, '_task_running', return_value=False), \
             patch.object(windows, '_auto_last_request', 0.), \
             patch.object(windows.win32gui, 'IsWindow', return_value=False):
            windows._maybe_auto_connect()
            dm.refresh.assert_called_once_with()
            self.assertEqual(dm.config['selected_hwnd'], 0)

    def test_auto_connect_runs_while_triggers_only_watch(self):
        """模糊保持和实时辅助一直轮转，不算有任务；普通任务、正在操作和正在启动时不刷新。"""
        from src.daily_flow.actions import acquire_window_lease
        dm = SimpleNamespace(hwnd_window=SimpleNamespace(exists=True, hwnd=20), capture_method=None,
                             refresh=Mock(), config={'selected_hwnd': 0})
        pump, task = SimpleNamespace(enabled=True), SimpleNamespace(enabled=False)
        executor = SimpleNamespace(current_task=pump, current_job=None, onetime_tasks=[task], trigger_tasks=[pump])
        controller = SimpleNamespace(starting=False)
        with patch.object(og, 'device_manager', dm), patch.object(og, 'exit_event', None, create=True), \
             patch.object(og, 'executor', executor), patch.object(og, 'app', SimpleNamespace(start_controller=controller)), \
             patch.object(windows, '_capture_ready', return_value=False), patch.object(windows, '_auto_last_request', 0.):
            controller.starting = True
            windows._maybe_auto_connect()
            controller.starting, task.enabled = False, True
            windows._maybe_auto_connect()
            task.enabled = False
            with acquire_window_lease():
                windows._maybe_auto_connect()
            dm.refresh.assert_not_called()
            windows._maybe_auto_connect()
            dm.refresh.assert_called_once_with()

    def test_maybe_auto_connect_repairs_none_selected_hwnd_to_zero(self):
        dm = SimpleNamespace(
            hwnd_window=SimpleNamespace(exists=True, hwnd=20),
            capture_method=None,
            refresh=Mock(),
            config={'selected_hwnd': None},
        )
        with patch.object(og, 'device_manager', dm), patch.object(og, 'exit_event', None, create=True), \
             patch.object(windows, '_capture_ready', return_value=False), \
             patch.object(windows, '_task_running', return_value=False), \
             patch.object(windows, '_auto_last_request', 0.), \
             patch.object(windows.win32gui, 'IsWindow', return_value=True):
            windows._maybe_auto_connect()
            dm.refresh.assert_called_once_with()
            self.assertEqual(dm.config['selected_hwnd'], 0)
