"""顶栏只看已有的窗口和截图连接。用原运行条和模拟时钟重放启动及刷新顺序。"""
import importlib.util
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests.test_startup_resize import FULL_HD, StartHarness


class AutoConnectTests(StartHarness):
    def test_refresh_skipped_by_busy_handler_does_not_use_an_attempt(self):
        self.build(FULL_HD)
        dm = self.manager
        dm.capture_method = None
        dm.refresh = Mock(side_effect=[None, True, True, True])
        for self.desktop.now in (10, 10.1, 12, 14, 16):
            self.windows._maybe_auto_connect()
        self.assertEqual(dm.refresh.call_count, 3)

    def test_window_events_from_failed_refresh_stop_and_recover(self):
        self.build(FULL_HD)
        dm = self.manager
        capture, dm.capture_method = dm.capture_method, None
        dm.refresh = Mock()
        for tick in range(10):  # 刷新自己也会发窗口变化，慢机器上可能超过两秒
            self.desktop.now = 10 + tick * 3
            self.windows._maybe_auto_connect()
        self.assertEqual(dm.refresh.call_count, 2)
        self.assertFalse(self.communicate.starting_emulator.emit.called)
        self.desktop.hwnd += 1
        self.desktop.now += 3
        self.windows._maybe_auto_connect()
        self.assertEqual(dm.refresh.call_count, 3)
        self.desktop.now += 3
        self.windows._maybe_auto_connect()
        dm.capture_method = capture
        self.windows._maybe_auto_connect()
        dm.capture_method = None
        self.desktop.now += 3
        self.windows._maybe_auto_connect()
        self.assertEqual(dm.refresh.call_count, 5)

    def test_restore_same_window_after_failed_attempts(self):
        self.build(FULL_HD)
        dm = self.manager
        dm.refresh, dm.capture_method = Mock(), None
        for tick, valid in enumerate((True, True, False, True)):
            self.window.pos_valid = valid
            self.desktop.now = 10 + tick * 3
            self.windows._maybe_auto_connect()
        self.assertEqual(dm.refresh.call_count, 3)


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('PySide6', 'ok', 'numpy')), '需要 OK 和 Qt')
class BarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from ok import og
        from ok.core import events
        from ok.ui.qt.kit.window import KitWindow
        from ok.ui.qt.shell import run_bar
        from src import look
        from src.look import shell
        self.now = 0
        self.window = SimpleNamespace(hwnd=7, exists=True, pos_valid=True)
        self.device = dict(device='windows', connected=True, resolution='1920x1080', imei='pc_7')
        self.dm = SimpleNamespace(hwnd_window=self.window, capture_method=None, config={'preferred': 'pc_7'},
                                  handler=SimpleNamespace(executing=None), do_refresh=Mock(),
                                  get_preferred_device=lambda: self.device, get_devices=lambda: [self.device],
                                  get_preferred_capture=lambda: 'WGC', windows_capture_config={})
        self.launch = SimpleNamespace(enable_after_start=True, enabled=False)
        self.executor = SimpleNamespace(paused=True, current_task=None, basic_options={}, exclusive_owner=None,
                                        onetime_tasks=[self.launch], connected=lambda: False)
        app = SimpleNamespace(tr=str, overlay_state=lambda: {'boxes': False})
        config = dict(game_name='白银之城', gui_title='ok-sp助手')
        for name, value in dict(app=app, config=config, executor=self.executor, device_manager=self.dm).items():
            self.enterContext(patch.object(og, name, value, create=True))
        self.bus = events.EventBus()
        for module in (events, run_bar):
            self.enterContext(patch.object(module, 'communicate', self.bus))
        self.enterContext(patch.object(run_bar, 'Handler'))  # 不注册热键
        self.enterContext(patch.object(shell, 'monotonic', lambda: self.now, create=True))
        self.assertTrue(look.install())
        self.addCleanup(look.uninstall)
        win = KitWindow()
        self.addCleanup(win.deleteLater)
        win.run_bar = self.bar = run_bar.RunBar(None)
        self.enterContext(patch.object(self.bar, 'isVisible', return_value=True))
        shell.header(win)
        self.pill = self.bar.connection_pill

    def check(self, when, text):
        self.now = when
        self.bar.refresh()
        self.assertEqual(self.pill.name_label.text(), text)
        connected = text == '游戏已连接'
        self.assertEqual(self.pill.connected, connected)
        self.assertEqual(self.pill.resolution_label.isHidden(), not connected)
        self.assertLessEqual(len(text), 9)

    def signal(self, when, done, error=None):
        self.now = when
        self.bus.starting_emulator.emit(done, error, 0 if done else 120)
        self.assertEqual(self.bar._state.starting, not done)

    def test_window_found_then_capture_failed(self):
        for tick in range(14):
            self.device['connected'] = tick % 2 == 0
            self.check(tick / 4, '正在连接' if tick < 8 else '截不到画面，请刷新')
        self.assertFalse(self.bar.timer.isActive())
        self.dm.capture_method = SimpleNamespace(hwnd_window=self.window, capture_hwnd=6, connected=lambda: True)
        self.check(6, '截不到画面，请刷新')
        self.dm.capture_method.capture_hwnd = 7
        self.device['connected'] = True
        self.bar._on_devices()
        self.assertTrue(self.bar.timer.isActive())
        self.check(7.9, '截不到画面，请刷新')
        self.check(8, '游戏已连接')
        self.assertEqual(self.pill.resolution_label.text(), '1920×1080')
        self.assertFalse(self.bar.timer.isActive())

    def test_refresh_never_widens_the_bar_for_a_moment(self):
        """框架刷新时先显示图标和标签，再由新界面藏掉：当场就要排好，不能等下一轮才缩回去。"""
        window = self.bar.window()
        window.resize(1100, 500)
        window.show()
        self.addCleanup(window.hide)
        for tick in range(4):
            self.signal(3*tick, False)
            for box in (self.bar.executor_button, self.pill):
                self.assertEqual(box.width(), box.sizeHint().width())
            self.app.processEvents()

    def test_repeated_capture_loss_does_not_leave_a_green_dot(self):
        capture = SimpleNamespace(hwnd_window=self.window, connected=lambda: True)
        self.dm.capture_method = capture
        self.check(.1, '正在连接')
        self.check(2.1, '游戏已连接')
        for tick in range(9):
            self.dm.capture_method = capture if tick % 2 else None
            self.check(5 + tick / 2, '正在连接')
        self.check(11, '截不到画面，请刷新')
        self.assertFalse(self.bar.timer.isActive())

    def test_slow_refresh_finishes_before_showing_failure(self):
        self.dm.handler.executing = self.dm.do_refresh
        self.check(.1, '正在连接')
        self.check(4, '正在连接')
        self.assertTrue(self.bar.timer.isActive())
        self.dm.handler.executing = None
        self.check(5, '正在连接')
        self.check(7, '截不到画面，请刷新')
        self.assertFalse(self.bar.timer.isActive())

    def test_open_panel_and_idle_button_agree_with_pill(self):
        labels = set()
        for tick in range(6):
            self.now = tick
            self.device['connected'] = tick % 2 == 0
            self.bar._on_devices()
            labels.add(self.bar.executor_button.text())
            self.bar.popover.refresh()
            self.assertEqual(self.bar.popover.status_pill.text(), self.pill.name_label.text())
        self.assertEqual(labels, {'启动白银之城'})
        self.assertIn('还原', self.pill.toolTip())

    def test_permission_report_is_not_guessed_and_clears_on_new_window(self):
        self.dm.capture_method = SimpleNamespace(hwnd_window=self.window, connected=lambda: True)
        self.check(.1, '正在连接')
        self.check(2.1, '游戏已连接')
        self.bus.notification.emit('无法核实来源，或以管理员身份运行助手。', None, True)
        self.check(5, '游戏已连接')
        self.bus.notification.emit('游戏权限高于助手，未发送输入。请退出助手后以管理员身份运行。', None, True)
        self.check(7, '请以管理员运行助手')
        self.window.hwnd = 8
        self.check(8, '请以管理员运行助手')
        self.check(10, '游戏已连接')

    def test_failure_despite_existing_capture_and_manual_refresh(self):
        self.dm.capture_method = SimpleNamespace(hwnd_window=self.window, connected=lambda: True)
        self.signal(.1, False)
        self.signal(1, True, '等待白银之城超时，未运行任务。未取得画面，停止输入。')
        self.check(3, '截不到画面，请刷新')
        self.device = self.device.copy()
        self.check(4, '截不到画面，请刷新')
        self.check(6, '游戏已连接')
        self.signal(7, True, '另一个助手正在等待白银之城，未重复启动。')
        self.check(9, '请只开一个助手')

    def test_start_handoff_then_timeout(self):
        self.window.hwnd, self.window.exists = 0, False
        self.device['connected'] = False
        self.signal(.1, False)
        self.launch.enabled = True
        self.executor.paused = False
        self.signal(.3, True)  # OK 启用启动任务，等第一帧最多 4 秒
        self.check(4.3, '正在连接')
        self.assertTrue(self.bar.message_label.isHidden())
        self.signal(4.4, False)
        self.launch.enabled = False
        for start in (5, 6, 7):
            self.signal(start, True)
            self.check(start + .4, '正在连接')
            self.signal(start + .5, False)
        self.signal(8, True, '等待白银之城超时，未运行任务。未找到游戏窗口。若未自动开始或遇到登录、更新，请在官方启动器继续。')
        self.executor.paused = True
        self.check(9.9, '正在连接')
        self.check(10, '没找到游戏窗口')
        self.assertFalse(self.bar.timer.isActive())

    def test_minimized_and_child_session_do_not_use_host_flag(self):
        self.window.pos_valid = False
        self.check(.1, '正在连接')
        self.check(2.1, '请还原游戏窗口')
        self.dm.child_session_config = {'resolution': FULL_HD}
        self.dm._active_capture = lambda: 'ChildSession'
        self.dm.hwnd_window = SimpleNamespace(is_child_session=True, hwnd=0, _info={})
        self.check(3, '请还原游戏窗口')
        self.check(5, '请检查子会话')
        self.dm.hwnd_window._info = dict(exists=True, width=1920, height=1080)
        self.dm.capture_method = SimpleNamespace(hwnd_window=self.dm.hwnd_window)
        self.device.update(connected=False, resolution='3840x2160')
        self.check(6, '请检查子会话')
        self.check(8, '游戏已连接')
        self.assertEqual(self.pill.resolution_label.text(), '1920×1080')

    def test_known_start_failure_and_retry(self):
        self.signal(.1, False)
        self.signal(1, True, '检测到多个游戏窗口。请只保留一个客户端，然后重试连接。')
        self.check(3, '请只留一个游戏窗口')
        self.signal(3.1, False)
        self.check(3.2, '请只留一个游戏窗口')
        self.check(5, '正在连接')
        self.signal(5.2, True, '未找到可核验的官方启动入口。请先从官方启动器进入游戏一次，助手会连接现有窗口。')
        self.check(7.2, '请检查启动器')
