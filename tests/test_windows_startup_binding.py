"""Regression: follow the packaged app entry through normal window binding."""
import os
from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import main
from src.config import GAME_CLASS, GAME_EXE, GAME_TITLE_RE

# 整个文件都在验证 Windows 窗口绑定与 OK 启动控制器：
# main.main() 与 src.windows / src.estate_live 导入时就需要 pywin32、psutil 和 OK 运行库。
if sys.platform == 'win32':
    import numpy as np
    from ok import og
    from src import estate_live as live, windows


@unittest.skipUnless(sys.platform == 'win32',
                     '需要 Windows：src.windows 与 src.estate_live 导入时依赖 pywin32、psutil 和 OK 运行库')
class WindowsStartupBindingTest(unittest.TestCase):
    def test_packaged_main_registers_without_game_window_or_sending_input(self):
        app = Mock()
        qt = Mock()
        try:
            with patch.object(sys, "argv", ["main.py"]), patch.dict(os.environ, {"OK_SP_GAME_EXE": ""}), \
                 patch("pyappify.is_package_install", return_value=True), \
                 patch("pyappify.install_portable_launcher") as install, \
                 patch("PySide6.QtWidgets.QApplication", return_value=qt), patch("PySide6.QtGui.QIcon"), \
                 patch.object(windows, "choose") as choose, \
                 patch.object(live, "LiveInput") as live_input, \
                 patch("src.estate_input.EstateInput") as estate_input, \
                 patch.object(live, "_selected", None), patch.object(main, "create_app", return_value=app) as create:
                main.main()
                choose.assert_not_called()
                self.assertIsNone(live._selected)
                live_input.assert_not_called()
                estate_input.assert_not_called()
            install.assert_called_once()
            qt.shutdown.assert_not_called()
            app.start.assert_called_once()
            config = create.call_args.args[0]
            self.assertEqual(config["windows"]["exe"], [GAME_EXE])
            self.assertEqual(config["windows"]["hwnd_class"], GAME_CLASS)
            self.assertIs(config["windows"]["title"], GAME_TITLE_RE)
            self.assertEqual(config["windows"]["capture_method"], ["WGC"])
            self.assertEqual(config["windows"]["interaction"], [windows.地产前台键鼠])
            self.assertFalse(config["windows"]["start_exe"])
            self.assertTrue(config["oksp_start_from_ui"])
            self.assertIn(["src.tasks.TrainingTask", "TrainingTask"], config["onetime_tasks"])
        finally:
            os.chdir(Path(__file__).resolve().parent.parent)

    def test_tools_still_uses_choose(self):
        try:
            with patch.object(sys, "argv", ["main.py", "--tools"]), \
                 patch("pyappify.is_package_install", return_value=True), \
                 patch("pyappify.install_portable_launcher"), \
                 patch.object(windows, "choose", return_value=None) as choose:
                main.main()
            choose.assert_called_once_with(tools=True)
        finally:
            os.chdir(Path(__file__).resolve().parent.parent)


@unittest.skipUnless(sys.platform == 'win32',
                     '需要 Windows：src.windows 与 src.estate_live 导入时依赖 pywin32、psutil 和 OK 运行库')
class GameDeviceStartTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(live, '_selected', None))
        self.enterContext(patch.object(live, '_startup_target', None))
        self.listener = self.enterContext(patch('pynput.keyboard.Listener'))
        self.now = 0.0
        self.game = (42, 'SilverPalace', GAME_EXE, GAME_EXE)
        self.target = live.Window(42, 88, 1., GAME_EXE, 'SilverPalace', GAME_CLASS, (1280, 720))
        self.ctrl = SimpleNamespace(
            start_timeout=3.0, window_stable_seconds=.5, check_device_error=Mock(return_value=None),
            _cancelled=Mock(return_value=False),
            exit_event=SimpleNamespace(is_set=lambda: False, wait=self.advance),
            resize_to_requested_size=Mock(), cancel_start=Mock(),
        )
        manager = SimpleNamespace(
            config={}, hwnd_window=SimpleNamespace(hwnd=42, pos_valid=True, width=1280, height=720),
            capture_method=SimpleNamespace(get_frame=lambda busy_wait=0: np.full((720, 1280, 3), 80, np.uint8)),
            do_refresh=Mock(),
        )
        self.manager = manager
        self.lock = Mock()
        self.lock.tryLock.return_value = True
        self.enterContext(patch.object(og, 'device_manager', manager))
        self.enterContext(patch.object(windows, 'time', SimpleNamespace(monotonic=lambda: self.now, time=windows.time.time)))
        self.enterContext(patch.object(windows, '_start_lock', return_value=self.lock))
        self.visible = self.enterContext(patch.object(windows, '_visible_game', return_value=self.game))
        self.enterContext(patch.object(windows, '_game_exited', return_value=False))
        self.identify = self.enterContext(patch.object(live.Window, 'identify', return_value=self.target))
        self.wgc = self.enterContext(patch.object(windows, '_capture_ready', return_value=True))
        self.dispatch = self.enterContext(patch.object(windows.os, 'startfile'))
        self.request = self.enterContext(patch('src.game_start.request_start', return_value='已请求启动'))
        # 启动器的识别和点击见 test_launcher_start；这里不得枚举真实桌面的窗口。
        self.play = SimpleNamespace(already_open=Mock(return_value=False), poll=Mock(return_value=None),
                                    reason='没有发现启动器', hint=None)
        self.make_play = self.enterContext(patch('src.game_start.LauncherPlay', return_value=self.play))
        self.f10 = self.enterContext(patch.object(windows, '_f10_pressed', return_value=False))
        signals = self.enterContext(patch('ok.core.events.communicate'))
        self.events = signals.starting_emulator.emit
        self.notice = signals.notification.emit

    def advance(self, seconds):
        self.now += seconds

    def test_gui_hook_connects_native_start_button_without_launching_at_open(self):
        self.ctrl._do_start = Mock()
        app = SimpleNamespace(config={'oksp_start_from_ui': True}, start_controller=self.ctrl)
        native = self.ctrl.start_device = Mock()
        windows.install_game_start(app)
        self.assertIs(self.ctrl.start_device, native)
        self.assertFalse(self.ctrl.start_exe)

    def test_login_task_uses_connection_result_and_blocks_daily_on_failure(self):
        from src.tasks.LauncherTask import LauncherTask
        executor, daily = Mock(), Mock()
        task = LauncherTask(executor, SimpleNamespace(start_controller=self.ctrl))
        executor.onetime_tasks = [task, daily]
        executor.paused = False
        task._enabled = True
        self.assertTrue(task.enable_after_start)
        window = executor.interaction.capture.hwnd_window
        window.is_foreground.return_value = False
        with patch('src.tasks.LauncherTask.enter_game', side_effect=RuntimeError) as login:
            with self.assertRaises(RuntimeError):
                task.run()
            login.assert_called_once_with(executor.interaction, task, already_running=True)
        executor.interaction.on_run.assert_called_once_with()
        window.bring_to_front.assert_called_once_with()
        daily.disable.assert_called_once()

    def first_binding(self, target):
        row = (target.hwnd, target.title, GAME_EXE, target.path)
        self.identify.return_value = target
        capture = SimpleNamespace(hwnd_window=SimpleNamespace(hwnd=target.hwnd), capture_hwnd=target.hwnd)
        with patch.object(windows.win32_window, 'find_all_visible_windows', return_value=[row]), \
             patch.object(live.win32gui, 'GetClassName', return_value=GAME_CLASS), \
             patch.object(live.win32process, 'GetWindowThreadProcessId', return_value=(1, target.pid)):
            live.refresh_binding(capture)

    def test_first_binding_allows_rebuilt_capture_and_new_size(self):
        self.assertTrue(windows._start_game_device(self.ctrl))
        resized = replace(self.target, size=(1920, 1080))
        self.first_binding(resized)
        self.assertEqual(live._selected, resized)

    def test_replacement_before_first_binding_drops_queue_until_new_start(self):
        queued = Mock()
        with patch.object(og, 'executor', SimpleNamespace(onetime_task_queue=[queued])):
            self.assertTrue(windows._start_game_device(self.ctrl))
            other = replace(self.target, hwnd=99, pid=92, path='D:/Other/' + GAME_EXE)
            with self.assertRaisesRegex(RuntimeError, '重新点击开始'):
                self.first_binding(other)
            queued.disable.assert_called_once_with()
            self.assertIsNone(live._selected)
            with self.assertRaises(RuntimeError):
                self.first_binding(self.target)
            self.assertTrue(windows._start_game_device(self.ctrl))
            self.first_binding(self.target)

    def test_pid_reuse_before_first_binding_is_rejected(self):
        self.assertTrue(windows._start_game_device(self.ctrl))
        with self.assertRaises(RuntimeError):
            self.first_binding(replace(self.target, started=10.))

    def test_short_f10_during_device_check_is_latched(self):
        def check():
            if self.listener.called:
                event = self.listener.call_args.kwargs['win32_event_filter']
                event(0x100, SimpleNamespace(vkCode=0x79))
                event(0x101, SimpleNamespace(vkCode=0x79))
        self.ctrl.check_device_error.side_effect = check
        self.assertFalse(windows._start_game_device(self.ctrl))
        self.ctrl.cancel_start.assert_called_once_with()
        self.ctrl.resize_to_requested_size.assert_not_called()
        self.listener.return_value.stop.assert_called_once_with()

    def test_larger_desktop_or_new_screen_is_read_again_while_waiting(self):
        # 真的用 OK 的位置判断。打开助手时桌面还是 1920×1080，左边的屏幕后来才接上。
        from ok.device.capture_methods.hwnd_window import check_pos
        window = self.manager.hwnd_window
        helper = 'ok.device.capture_methods.hwnd_window.get_monitors_bounds'
        now = [(0, 0, 3840, 2160), (-2560, 0, 0, 1440)]
        for x, width, height in ((0, 3840, 2160), (-2560, 2560, 1440)):
            with self.subTest(x=x), patch(helper, return_value=now):
                window.monitors_bounds = [(0, 0, 1920, 1080)]

                def refresh(current=False):
                    window.pos_valid = check_pos(x, 0, width, height, window.monitors_bounds)
                refresh()
                self.assertFalse(window.pos_valid)
                self.manager.do_refresh = Mock(side_effect=refresh)
                self.now = 0.
                self.assertTrue(windows._start_game_device(self.ctrl))
                self.manager.do_refresh.assert_called_once_with(True)

    def test_monitor_refresh_needs_a_window_and_survives_a_switching_screen(self):
        windows._refresh_monitors(None)
        windows._refresh_monitors(SimpleNamespace())
        window = SimpleNamespace(monitors_bounds=['旧'])
        with patch('ok.device.capture_methods.hwnd_window.get_monitors_bounds',
                   side_effect=windows.pywintypes.error(1461, 'GetMonitorInfo', '')):
            windows._refresh_monitors(window)
        self.assertEqual(window.monitors_bounds, ['旧'])

    def test_task_waits_only_for_unfinished_ocr_before_checking_the_game(self):
        self.ctrl.ocr_loading = lambda: self.now < .2
        self.visible.side_effect = lambda: self.game if self.now >= .2 else self.fail('还没准备好就查了窗口')
        self.assertTrue(windows._start_game_device(self.ctrl))
        self.notice.assert_called_once()
        self.assertIn('文字识别', self.notice.call_args.args[0])
        self.assertLess(self.now, 1)
        self.notice.reset_mock()
        self.assertTrue(windows._start_game_device(self.ctrl))
        self.notice.assert_not_called()

    def test_stalled_ocr_stops_at_the_start_timeout(self):
        from src.daily_flow.failure import Kind, known_cause
        self.ctrl.ocr_loading = lambda: self.now < 10
        self.assertFalse(windows._start_game_device(self.ctrl))
        self.assertAlmostEqual(self.now, self.ctrl.start_timeout)
        self.visible.assert_not_called()
        message = self.events.call_args.args[1]
        self.assertIn('文字识别', message)
        self.assertEqual(known_cause(message).kind, Kind.TIMEOUT)

    def test_cancel_while_waiting_for_ocr_never_starts_the_game(self):
        self.ctrl.ocr_loading = lambda: self.now < 1
        self.f10.side_effect = lambda: self.now >= .1
        self.assertFalse(windows._start_game_device(self.ctrl))
        self.ctrl.cancel_start.assert_called_once_with()
        self.visible.assert_not_called()
        self.request.assert_not_called()
        self.listener.return_value.stop.assert_called_once_with()

    def test_open_game_is_reused_and_wgc_checked(self):
        self.assertTrue(windows._start_game_device(self.ctrl, initial_refresh_done=True))
        self.request.assert_not_called()
        self.dispatch.assert_not_called()
        self.ctrl.check_device_error.assert_called_once_with()

    def test_same_client_reconnects_after_wgc_gap_and_resize(self):
        self.visible.side_effect = lambda: None if self.now == .75 else self.game
        resized = replace(self.target, size=(1920, 1080))
        self.identify.side_effect = lambda hwnd: resized if self.now >= 1 else self.target
        self.wgc.side_effect = lambda *_: self.now >= 1
        self.assertTrue(windows._start_game_device(self.ctrl))
        self.assertGreaterEqual(self.now, 1.4)
        self.ctrl.cancel_start.assert_not_called()

    def test_replacement_during_wgc_wait_requires_new_start(self):
        replacement = replace(self.target, pid=99)
        self.visible.side_effect = lambda: None if self.now == .75 else self.game
        self.identify.side_effect = lambda hwnd: replacement if self.now >= 1 else self.target
        self.wgc.side_effect = lambda *_: self.now >= 1
        self.assertFalse(windows._start_game_device(self.ctrl))
        self.ctrl.cancel_start.assert_called_once_with()
        self.ctrl.resize_to_requested_size.assert_not_called()
        self.assertTrue(windows._start_game_device(self.ctrl))

    def test_reused_pid_between_initial_check_and_first_poll_is_rejected(self):
        replacement = replace(self.target, started=2.)
        self.identify.side_effect = [self.target, replacement]
        self.assertFalse(windows._start_game_device(self.ctrl))
        self.ctrl.cancel_start.assert_called_once_with()
        self.ctrl.check_device_error.assert_not_called()

    def request_resize(self):
        self.enterContext(patch.object(og, 'ok', SimpleNamespace(args={'resize': (1920, 1080)}), create=True))

    def test_resize_cannot_complete_start_after_deadline(self):
        self.request_resize()
        self.ctrl.resize_to_requested_size.side_effect = lambda: self.advance(self.ctrl.start_timeout)
        self.assertFalse(windows._start_game_device(self.ctrl))
        self.ctrl.cancel_start.assert_called_once_with()
        self.assertIn('超时', self.events.call_args.args[1])

    def test_changed_path_during_resize_cancels_start(self):
        self.request_resize()
        other = 'D:/Other/' + GAME_EXE
        def switch_client():
            self.visible.return_value = (*self.game[:3], other)
            self.identify.return_value = replace(self.target, path=other)
        self.ctrl.resize_to_requested_size.side_effect = switch_client
        self.assertFalse(windows._start_game_device(self.ctrl))
        self.ctrl.resize_to_requested_size.assert_called_once_with()
        self.ctrl.cancel_start.assert_called_once_with()

    def test_closed_game_requests_one_launch_then_waits_for_wgc(self):
        self.visible.side_effect = lambda: self.game if self.now >= .75 else None
        self.wgc.side_effect = lambda *a: self.now >= 1.75
        launcher = Path('D:/Games/SilverPalaceLauncherCN/Launcher.exe')
        def try_launch(_desktop, _processes, _url, *, game_path, open_launcher, play):
            self.assertIs(play, self.play)
            self.assertTrue(open_launcher(launcher))
            return '已请求启动'
        self.request.side_effect = try_launch
        self.assertTrue(windows._start_game_device(self.ctrl, initial_refresh_done=True))
        self.request.assert_called_once()
        self.dispatch.assert_called_once_with(str(launcher), cwd=str(launcher.parent))
        self.ctrl.check_device_error.assert_called_once_with()
        self.assertGreaterEqual(self.now, 1.75)
        self.lock.unlock.assert_called_once_with()

    def test_start_wait_uses_official_play_without_skipping_wgc(self):
        self.visible.side_effect = lambda: self.game if self.now >= 1.0 else None
        self.wgc.side_effect = lambda *args: self.now >= 1.75
        self.play.poll.side_effect = ['invoked', None, None, None]
        self.assertTrue(windows._start_game_device(self.ctrl))
        self.make_play.assert_called_once()
        self.assertEqual(self.play.poll.call_count, 4)
        self.ctrl.check_device_error.assert_called_once_with()
        self.assertGreaterEqual(self.now, 1.75)

    def test_timeout_discards_tasks_and_releases_lock(self):
        self.visible.return_value = None
        self.assertFalse(windows._start_game_device(self.ctrl))
        self.request.assert_called_once()
        self.ctrl.cancel_start.assert_called_once_with()
        self.ctrl.check_device_error.assert_not_called()
        self.lock.unlock.assert_called_once_with()
        self.assertIn('超时', self.events.call_args.args[1])

    def test_user_cancel_during_wait_never_runs_task(self):
        self.visible.return_value = None
        self.ctrl._cancelled.side_effect = lambda: self.now >= .25
        self.assertFalse(windows._start_game_device(self.ctrl))
        self.request.assert_called_once()
        self.ctrl.check_device_error.assert_not_called()
        self.lock.unlock.assert_called_once_with()

    def test_ambiguous_game_windows_do_not_launch_or_run(self):
        self.visible.side_effect = RuntimeError('检测到多个游戏窗口')
        self.assertFalse(windows._start_game_device(self.ctrl))
        self.request.assert_not_called()
        self.dispatch.assert_not_called()
        self.ctrl.cancel_start.assert_called_once_with()
        self.assertIn('多个', self.events.call_args.args[1])

    def test_f10_held_before_start_cancels_pending_tasks_without_launching(self):
        self.f10.return_value = True
        self.assertFalse(windows._start_game_device(self.ctrl))
        self.make_play.assert_not_called()
        self.request.assert_not_called()
        self.dispatch.assert_not_called()
        self.lock.tryLock.assert_not_called()
        self.ctrl.check_device_error.assert_not_called()
        self.ctrl.cancel_start.assert_called_once_with()

    def test_f10_after_launch_request_cancels_before_official_launcher_poll(self):
        self.visible.return_value = None
        pressed = {'value': False}

        def launch(*_args, **_kwargs):
            pressed['value'] = True
            return '已请求启动'

        self.request.side_effect = launch
        self.f10.side_effect = lambda: pressed['value']
        self.assertFalse(windows._start_game_device(self.ctrl))
        self.make_play.assert_called_once()
        self.play.poll.assert_not_called()
        self.request.assert_called_once()
        self.ctrl.check_device_error.assert_not_called()
        self.ctrl.cancel_start.assert_called_once_with()
        self.lock.unlock.assert_called_once_with()
