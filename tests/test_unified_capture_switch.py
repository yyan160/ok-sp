"""--child-session 与默认启动的配置、输入互斥和「开始」分流。用真实的 OK 设备管理器，不连接窗口。"""
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

if sys.platform == 'win32':
    from ok.device import DeviceManager as dm_module
    from src import estate_live, windows


@unittest.skipUnless(sys.platform == 'win32', '需要 Windows：src.windows 导入时依赖 pywin32 和 OK 运行库')
class UnifiedCaptureTests(unittest.TestCase):
    def manager(self, config, **saved):
        """走真实的 __init__；saved 是上次保存的截图和输入方式。"""
        values = {'preferred': 'pc', 'capture': 'windows', 'interaction': '', **saved}
        with patch.object(dm_module, 'Config', return_value=values), patch.object(dm_module, 'Handler'), \
                patch.object(dm_module, 'HwndWindow'), patch.object(dm_module, 'IS_WINDOWS', True), \
                patch.object(dm_module, '_running_in_child_session', return_value=False):
            dm = dm_module.DeviceManager(config)
        dm.device_dict = {'pc': {'device': 'windows', 'imei': 'pc'}}
        return dm

    def use(self, dm):
        self.enterContext(patch('ok.og', SimpleNamespace(device_manager=dm, executor=SimpleNamespace(
            is_executor_thread=lambda: True, current_task=None, current_job=None))))
        return dm

    def test_child_entry_offers_both_and_pairs_the_input(self):
        config = windows.connect_child_session()
        dm = self.manager(config, capture='WGC')
        self.assertEqual(dm.available_capture_methods(), ['WGC', 'ChildSession'])
        self.assertEqual(dm.available_interaction_methods(), ['地产前台键鼠'])
        dm.set_capture('ChildSession')
        self.assertEqual(dm.available_interaction_methods(), ['ChildSession'])
        dm.set_capture('WGC')
        self.assertIs(dm.win_interaction_class, windows.地产前台键鼠)

    def test_default_launch_never_shows_or_loads_the_child_session(self):
        """包括上次用 --child-session 时保存了 ChildSession 的情况。"""
        with patch.dict(sys.modules, {'src.child_session_runtime': None}):  # 导入会失败
            config = windows.game_config()
            windows.configure(config)
            self.assertNotIn('child_session', config)
            dm = self.use(self.manager(config, capture='ChildSession', interaction='ChildSession'))
            self.assertEqual(dm.available_capture_methods(), ['WGC'])
            self.assertEqual(dm.get_preferred_capture(), 'WGC')
            self.assertEqual(dm.get_preferred_interaction(), '地产前台键鼠')
            self.assertIs(dm.win_interaction_class, windows.地产前台键鼠)
            self.assertFalse(dm.uses_child_session())
            self.assertFalse(windows._use_child_backend(dm))
            driver = Mock()
            self.assertIs(windows.地产前台键鼠(None)._new_input(driver), driver.return_value)

    def test_host_input_is_blocked_while_the_child_session_is_used_or_failed(self):
        dm = self.use(self.manager(windows.connect_child_session(), capture='ChildSession'))
        host = windows.地产前台键鼠(None)
        late = estate_live.LiveInput.__new__(estate_live.LiveInput)  # 切换前创建的驱动
        late.capture, late.hwnd_window = SimpleNamespace(capture_hwnd=0), None
        late.check_window, late.target = Mock(), 101
        with patch.object(estate_live.win32api, 'GetAsyncKeyState', return_value=0):
            for failed, message in ((False, '未发送宿主输入'), (True, '未发送宿主输入')):
                with self.subTest(failed=failed):
                    dm._ok_switch_failed = failed
                    self.assertRaisesRegex(RuntimeError, message, host.foreground_input)
                    self.assertRaisesRegex(RuntimeError, message, host.estate_input)
                    self.assertRaisesRegex(RuntimeError, '截图目标已切换', late.check)
                    self.assertRaisesRegex(RuntimeError, '截图目标已切换', late.clickable)
            dm._ok_switch_failed = False
            dm.config['capture'] = 'WGC'
            late._check_binding()
            dm._ok_switch_seq, dm._ok_switch_applied_seq = 2, 1  # 切走又切回，尚未执行
            self.assertRaisesRegex(RuntimeError, '截图目标已切换', late.check)
            self.assertRaisesRegex(RuntimeError, '未发送宿主输入', host.foreground_input)
            assist = SimpleNamespace()  # 常驻任务改用停止异常，OK 不会关掉它的开关
            with patch('ok.og.executor', SimpleNamespace(current_task=assist, trigger_tasks=[assist])):
                from ok.task.exceptions import TaskDisabledException
                self.assertRaises(TaskDisabledException, late.check)
                self.assertRaises(TaskDisabledException, host.foreground_input)
            dm._ok_switch_applied_seq = 2
            late._check_binding()
            dm._ok_switch_failed = True  # 切回宿主时失败
            self.assertRaisesRegex(RuntimeError, '截图目标已切换', late.check)

    def test_start_follows_the_current_capture(self):
        dm = self.use(self.manager(windows.connect_child_session(), capture='ChildSession'))
        native = Mock(return_value='child')
        controller = SimpleNamespace(start_device=native, start_exe=False, _do_start=Mock())
        with patch.object(windows, '_start_game_device', return_value='host') as host:
            windows.install_game_start(SimpleNamespace(config=windows.connect_child_session(),
                                                       start_controller=controller))
            self.assertEqual(controller.start_device(initial_refresh_done=True), 'child')
            native.assert_called_once_with(initial_refresh_done=True)
            dm.config['capture'] = 'WGC'
            self.assertEqual(controller.start_device(initial_refresh_done=True), 'host')
            host.assert_called_once_with(controller, initial_refresh_done=True)
            dm._ok_switch_failed = True
            self.assertRaisesRegex(RuntimeError, '点刷新重试', controller.start_device)
        self.assertEqual((native.call_count, host.call_count), (1, 1))

    def test_window_events_do_not_reconnect_the_host_during_child_use(self):
        dm = self.use(self.manager(windows.connect_child_session(), capture='ChildSession'))
        dm.hwnd_window = SimpleNamespace(exists=True, hwnd=101)
        dm.refresh = Mock()
        with patch.object(windows, '_auto_last_request', -10.0), patch.object(windows, '_clear_stale_selected'):
            windows._maybe_auto_connect()
            dm.refresh.assert_not_called()
            dm.config['capture'] = 'WGC'
            windows._maybe_auto_connect()
            dm.refresh.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
