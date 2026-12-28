"""任务计划程序、已开窗口和游戏都是替身。不给系统登记任务。"""
import ctypes
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import main
from src import daily_timer as timer, daily_timer_start as start
from src.daily_flow.window_lease import default_lease_manager

SID = 'S-1-5-21-123'
EXE = Path('D:/games & tools/ok-sp.exe')
NEXT = datetime(2026, 12, 28, 5, 30)


class Folder:
    def __init__(self):
        self.tasks = {}
        self.writes = []

    def GetTask(self, name):
        if name not in self.tasks:
            exc = OSError()
            exc.hresult = -2147024894
            raise exc
        return self.tasks[name]

    def RegisterTask(self, name, xml, flags, user, password, logon):
        if password is not None:    # 真的 Windows：空文字也算给了密码，会报用户名或密码不正确
            exc = OSError()
            exc.hresult = -2147023570
            raise exc
        self.writes.append((name, flags, user, password, logon))
        self.tasks[name] = NS(Xml=xml, NextRunTime=NEXT, Enabled=True, LastRunTime=NEXT - timedelta(days=1))

    def DeleteTask(self, name, flags):
        self.writes.append((name, flags))
        del self.tasks[name]


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.folder = Folder()

    def request(self, action='read', at='05:30', exe=EXE):
        return timer.schedule(self.folder, SID, exe, action, at)

    def create(self):
        self.request('create')
        return next(iter(self.folder.tasks.values()))

    def test_long_path_from_the_launcher_is_the_same_folder(self):
        self.assertEqual(str(timer.plain('\\\\?\\E:\\games\\working')), 'E:\\games\\working')
        for path in ('E:\\games\\working', '\\\\?\\UNC\\nas\\working', '/games/working'):
            self.assertEqual(timer.plain(path), path)

    def test_create_update_delete_are_per_user_and_read_back(self):
        self.assertFalse(self.request().at)
        self.assertFalse(self.folder.writes)
        task = self.create()
        name = next(iter(self.folder.tasks))
        self.assertIn('一键日常', name)
        self.assertEqual(self.folder.writes, [(name, 2, SID, None, 3)])
        self.assertEqual(self.request().text, '每天 05:30 开始，下次 12 月 28 日 05:30')
        for part in ('InteractiveToken', 'HighestAvailable', '<WakeToRun>false', '<StartWhenAvailable>false',
                     '<ExecutionTimeLimit>PT0S', '<MultipleInstancesPolicy>Parallel', 'games &amp; tools',
                     '<Arguments>--daily-timer -t DailyUnifiedTask</Arguments>'):
            self.assertIn(part, task.Xml)
        other = timer.schedule(self.folder, SID + '4', EXE, 'create', '10:30')
        self.assertEqual(other.at, '10:30')
        # 替身保留不同的下次时间，确保不是用刚写入的时刻推算。
        self.assertEqual(self.request('change', '00:01').text, '每天 00:01 开始，下次 12 月 28 日 05:30')
        self.assertEqual(self.folder.writes[-1], (name, 4, SID, None, 3))
        self.assertFalse(self.request('remove').at)
        self.assertEqual(list(self.folder.tasks), [name + '4'])
        self.assertEqual(self.folder.writes[-1], (name, 0))

    def test_foreign_task_is_never_replaced_or_removed(self):
        task = self.create()
        original = task.Xml
        for value in (SID, timer.SOURCE, timer.ARGS, 'ok-sp.exe'):
            task.Xml = original.replace(value, '另一个任务')
            for action in ('read', 'create', 'change', 'repair', 'remove', 'due'):
                self.assertEqual(self.request(action).text, timer.FOREIGN)
        self.assertEqual(len(self.folder.writes), 1)

    def test_no_success_message_when_windows_ignores_a_change(self):
        self.create()
        self.folder.RegisterTask = Mock()
        result = self.request('change', '23:59')
        self.assertIn('没有按要求保存', result.text)
        self.assertEqual(result.at, '05:30')

    def test_moved_or_disabled_needs_explicit_repair(self):
        task = self.create()
        moved = Path('D:/new/ok-sp.exe')
        self.assertTrue(self.request(exe=moved).repair)
        self.assertTrue(self.request('change', exe=moved).error)
        self.assertFalse(self.request('due', exe=moved).due)
        task.Enabled = False
        self.assertTrue(self.request().repair)
        self.assertEqual(len(self.folder.writes), 1)
        self.assertFalse(self.request('repair', exe=moved).repair)
        self.assertIn(str(moved), self.folder.GetTask(self.folder.writes[-1][0]).Xml)

    def test_fixed_time_and_recent_windows_trigger_required(self):
        for at in ('24:00', '07:60', '5:30', '00:00 -e'):
            self.assertTrue(self.request('create', at).error)
        self.assertFalse(self.folder.writes)
        task = self.create()
        with patch.object(timer, 'datetime') as dt:
            dt.now.return_value = task.LastRunTime + timedelta(seconds=15)
            self.assertEqual(self.request('due').due, '2026-12-27 05:30')
            dt.now.return_value += timedelta(minutes=5)
            self.assertFalse(self.request('due').due)
            task.LastRunTime = dt.now.return_value
            self.assertFalse(self.request('due').due)

    def test_top_level_launcher_checked_against_package(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        working = root / 'data/apps/ok-sp/working'
        working.mkdir(parents=True)
        exe = root / 'ok-sp.exe'
        exe.write_bytes(b'launcher')
        digest = hashlib.sha256(exe.read_bytes()).hexdigest()
        meta = dict(files={'pyappify-launcher.exe': {'sha256': digest}})
        (working.parent / 'pyappify-package.json').write_text(json.dumps(meta), encoding='utf-8')
        self.assertEqual(timer.installation(working), exe)
        self.assertIsNone(timer.installation(root))
        if os.name == 'nt':     # 启动器打开助手时是这种长路径，要认成同一个目录
            self.assertEqual(timer.installation(Path('\\\\?\\' + str(working))), exe)
        exe.write_bytes(b'other')
        self.assertIsNone(timer.installation(working))
        self.assertTrue(self.request('create', exe=None).error)
        self.assertFalse(self.folder.writes)

    def test_no_rights_and_com_failure(self):
        api = Mock()
        com = Mock()
        with patch.dict(sys.modules, {'win32api': api, 'win32security': api, 'win32com.client': com}):
            api.OpenProcessToken.side_effect = PermissionError()
            self.assertEqual(timer._worker('create', '05:30').text, timer.DENIED)
            api.OpenProcessToken.side_effect = RuntimeError()
            self.assertEqual(timer._worker('remove', '').text, timer.FAILED)
            com.Dispatch.assert_not_called()

    def test_hidden_worker_has_deadline(self):
        with patch.object(timer, 'os', NS(name='nt')), patch.object(subprocess, 'CREATE_NO_WINDOW', 8, create=True), \
                patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired([], 6)) as run:
            self.assertEqual(timer.request('read').text, timer.TIMEOUT)
            self.assertEqual(run.call_args.kwargs['creationflags'], 8)
            self.assertEqual(run.call_args.kwargs['timeout'], 6)
            self.assertNotIn('shell', run.call_args.kwargs)

    def test_only_the_unlocked_default_desktop_is_accepted(self):
        with patch.object(ctypes, 'windll', Mock(), create=True) as dll:
            user = dll.user32
            user.OpenInputDesktop.return_value = 0
            self.assertFalse(start.unlocked())
            user.OpenInputDesktop.return_value = 10
            for name in ('Winlogon', 'Default'):
                def read(handle, key, buffer, size, used):
                    buffer.value = name
                    return True
                user.GetUserObjectInformationW.side_effect = read
                self.assertEqual(start.unlocked(), name == 'Default')
            self.assertEqual(user.CloseDesktop.call_count, 2)
            user.SwitchDesktop.assert_not_called()


class StartTests(unittest.TestCase):
    def setUp(self):
        self.task = NS(enabled=False, first_run_alert=None, config={'每日送礼': False, '预算': 0})
        self.controller = NS(starting=False, start=Mock())
        self.executor = NS(onetime_tasks=[self.task], onetime_task_queue=[], exclusive_owner=None)
        self.runtime = NS(config={}, task_executor=self.executor, app=NS(start_controller=self.controller),
                          get_onetime_task=Mock(return_value=self.task))
        self.state = timer.State('计划正常', '05:30', due='2026-12-28 05:30')
        self.enterContext(patch.object(timer, 'LOG', Path(self.enterContext(TemporaryDirectory())) / 'timer.log'))
        self.unlock = self.enterContext(patch.object(start, 'unlocked', return_value=True))
        self.idle = self.enterContext(patch('src.daily_flow.player_input.player_idle', return_value=30))
        self.game = self.enterContext(patch.object(start, 'game_reason', return_value=''))

    def test_running_queued_exclusive_paused_and_held_are_skipped(self):
        for obj, field, value in ((self.controller, 'starting', True), (self.executor, 'onetime_task_queue', [1]),
                                  (self.executor, 'exclusive_owner', '其他任务'), (self.task, 'enabled', True)):
            with patch.object(obj, field, value):
                self.assertEqual(start.reason(self.runtime), start.BUSY)
        with default_lease_manager().acquire():
            start.start_open(self.runtime, None, self.state)
        self.assertIn(start.BUSY, timer.last_message())
        self.controller.start.assert_not_called()
        self.game.assert_not_called()

    def test_no_question_lock_takeover_and_recheck_after_recognition(self):
        self.task.first_run_alert = '确认'
        self.assertIn('首次', start.reason(self.runtime))
        self.task.first_run_alert = None
        self.unlock.return_value = False
        self.assertEqual(start.reason(self.runtime), start.LOCKED)
        self.unlock.return_value = True
        self.idle.side_effect = [1, 30, 1]
        self.assertIn('鼠标', start.reason(self.runtime))
        self.assertIn('鼠标', start.reason(self.runtime))
        self.game.assert_called_once()

    def test_a_touch_at_the_set_time_only_delays_the_start(self):
        for busy, seconds in ((3, 6), (99, 60)):       # 碰了一下，几秒后就没人动了；一直有人在用，一分钟后跳过
            with self.subTest(busy=busy):
                self.controller.start.reset_mock()
                self.runtime.config.clear()
                now, idle = [100.], iter([1]*busy + [30]*9)
                self.idle.side_effect = lambda: next(idle)

                def later(window, action):
                    now[0] += 2
                    action()
                with patch.object(start, 'monotonic', lambda: now[0]), patch.object(start, 'look_again', later):
                    start.start_open(self.runtime, None, self.state)
                self.assertEqual(now[0]-100, seconds)
                self.assertEqual(self.controller.start.called, busy == 3)
                self.assertIn('已请求开始' if busy == 3 else start.TOUCHED, timer.last_message())

    def test_a_closed_helper_waits_for_the_same_quiet_moment(self):
        """助手没开、到点才打开时也一样：几秒后没人动了就开始，一直有人在用，一分钟后跳过；别的原因不等。"""
        for busy, locked, seconds in ((0, False, 0), (3, False, 6), (99, False, 60), (0, True, 0)):
            with self.subTest(busy=busy, locked=locked):
                now, idle = [100.], iter([1]*busy + [30]*9)
                self.idle.side_effect = lambda: next(idle)
                self.unlock.return_value = not locked

                def rest(wait):
                    now[0] += wait
                with patch.object(start, 'monotonic', lambda: now[0]), patch.object(start, 'sleep', rest):
                    problem = start.closed_reason(self.runtime)
                self.assertEqual(now[0]-100, seconds)
                self.assertEqual(problem, start.LOCKED if locked else start.TOUCHED if busy == 99 else '')

    def test_other_reasons_are_not_waited_for(self):
        self.unlock.return_value = False
        with patch.object(start, 'look_again') as later:
            start.start_open(self.runtime, None, self.state)
        later.assert_not_called()
        self.assertIn(start.LOCKED, timer.last_message())

    def test_open_idle_uses_original_task_once_without_changing_permissions(self):
        start.start_open(self.runtime, None, timer.State('已关闭'))
        self.controller.start.assert_not_called()
        start.start_open(self.runtime, None, self.state)
        start.start_open(self.runtime, None, self.state)
        self.controller.start.assert_called_once_with(self.task)
        self.runtime.get_onetime_task.assert_called_with('DailyUnifiedTask')
        self.assertEqual(self.task.config, {'每日送礼': False, '预算': 0})
        self.assertIn('已经收到', timer.last_message())

    def test_start_error_is_reported_without_retry(self):
        self.controller.start.side_effect = RuntimeError()
        start.start_open(self.runtime, None, self.state)
        self.controller.start.assert_called_once()
        self.assertIn('未能启动任务', timer.last_message())

    def test_existing_ok_lock_forwards_without_start_or_termination(self):
        process, events = Mock(), Mock()
        process._try_create_instance_lock.return_value = None
        with patch.dict(sys.modules, {'ok.util': NS(process=process), 'win32event': events}):
            self.assertFalse(start._take_or_forward())
            events.SetEvent.assert_called_once_with(events.OpenEvent.return_value)
            process.check_mutex.assert_not_called()
            process._retain_mutex.assert_not_called()
            process._try_create_instance_lock.return_value = 42
            self.assertTrue(start._take_or_forward())
            process._retain_mutex.assert_called_once()
            events.SetEvent.assert_called_once()
            process._try_create_instance_lock.return_value = None
            events.OpenEvent.side_effect = OSError()
            self.assertFalse(start._take_or_forward())
            self.assertIn('不能接收', timer.last_message())

    def test_event_alone_never_grants_permission(self):
        events, watch = Mock(), Mock()
        self.runtime.app.app = Mock()
        self.runtime.app.main_window = Mock()
        events.WaitForSingleObject.side_effect = [258, 0]
        with patch.dict(sys.modules, {'win32event': events, 'PySide6.QtCore': NS(QTimer=watch)}), \
                patch.object(timer, 'run_request') as request, patch.object(start, 'record') as record:
            start.listen(self.runtime)
            poll = watch.return_value.timeout.connect.call_args.args[0]
            poll()
            request.assert_not_called()
            poll()
            self.assertEqual(request.call_args.args[1], 'due')
            request.call_args.args[-1](timer.State('已取消'))
            record.assert_called_once_with('已取消', self.runtime.app.main_window)
            self.controller.start.assert_not_called()

    def test_bad_args_no_elevation_or_unregistered_plan(self):
        with patch.object(ctypes, 'windll', Mock(), create=True) as dll, patch.dict(os.environ, OK_SP_GAME_EXE=''), \
                patch.object(start, '_take_or_forward', return_value=True) as take, \
                patch.object(timer, 'request', return_value=timer.State('未开启')) as request:
            args = timer.ARGS.split()
            self.assertFalse(start.prepare([*args, '-e']))
            dll.shell32.IsUserAnAdmin.return_value = False
            self.assertFalse(start.prepare(args))
            take.assert_not_called()
            dll.shell32.IsUserAnAdmin.return_value = True
            self.assertFalse(start.prepare(args))
            request.assert_called_once_with('due')
            request.return_value = self.state
            self.assertEqual(start.prepare(args), self.state.due)

    def test_timed_cli_keeps_launcher_and_never_uses_exit_or_runas(self):
        fake = NS(game_config=lambda: {'onetime_tasks': [list(x) for x in main.MANUAL_TASKS]}, choose=Mock())
        modules = {'pyappify': NS(is_package_install=lambda: False), 'src.windows': fake}
        with patch.dict(sys.modules, modules), patch.dict(os.environ, OK_SP_GAME_EXE=''), patch.object(os, 'chdir'), \
                patch.object(main, 'create_app') as build, patch.object(main, 'ensure_task_admin') as admin, \
                patch.object(start, 'prepare', return_value=self.state.due), patch.object(sys, 'platform', 'win32'):
            for problem in ('', start.BUSY):
                with patch.object(sys, 'argv', ['main.py', *timer.ARGS.split()]), \
                        patch.object(start, 'reason', return_value=problem):
                    main.main()
                    self.assertEqual(sys.argv[1:], ['-t', 'DailyUnifiedTask'])
                    self.assertEqual(build.call_args.args[0]['onetime_tasks'][0][1], 'LauncherTask')
                    self.assertEqual(build.call_args.args[0]['oksp_timer_trigger'], self.state.due)
            admin.assert_not_called()
            build.return_value.start.assert_called_once()
            build.return_value.quit.assert_called_once()


class GameTests(unittest.TestCase):
    def setUp(self):
        import src
        from src.daily_flow.modules import combat, fight_icon

        self.windows = self.enterContext(patch.object(src, 'windows', Mock(), create=True))
        self.running = self.enterContext(patch('src.game_start._game_process_present', return_value=False))
        self.windows._identify.return_value = NS(hwnd=10, size=(1920, 1080))
        self.capture = self.windows.ensure_capture.return_value
        self.capture.hwnd_window.hwnd = 10
        import numpy as np
        self.capture.get_frame_for_probe.side_effect = lambda timeout: np.zeros((1080, 1920, 4), dtype=np.uint8)
        self.icon = self.enterContext(patch.object(fight_icon, 'visible', return_value=False))
        self.player = self.enterContext(patch.object(combat, 'Player')).return_value
        self.player.clock = False
        self.player.step.return_value = {'page': 'unknown'}
        self.task = Mock()
        self.task.main_page.return_value = '大世界'

    def test_game_closed_or_hidden(self):
        self.windows._visible_game.return_value = None
        self.assertFalse(start.game_reason(self.task))
        self.running.return_value = True
        self.assertEqual(start.game_reason(self.task), start.UNCLEAR)
        self.windows.ensure_capture.assert_not_called()

    def test_fight_countdown_and_lost_focus_rejected(self):
        self.icon.return_value = True
        self.assertIn('战斗', start.game_reason(self.task))
        self.icon.return_value = False
        self.player.clock = True
        self.assertIn('战斗', start.game_reason(self.task))
        self.player.clock = False
        self.player.step.return_value = {'page': 'combat'}
        self.assertIn('战斗', start.game_reason(self.task))
        self.capture.hwnd_window.is_foreground.return_value = False
        self.assertIn('前台', start.game_reason(self.task))
        self.task.main_page.assert_not_called()

    def test_requires_two_matching_known_pages_and_same_window(self):
        self.assertFalse(start.game_reason(self.task))
        self.assertEqual(self.task.main_page.call_count, 2)
        for pages in ([None], ['大世界', '主菜单']):
            self.task.main_page.side_effect = pages
            self.assertEqual(start.game_reason(self.task), start.UNCLEAR)
        self.task.main_page.side_effect = None
        self.windows._identify.side_effect = [self.windows._identify.return_value, NS(hwnd=20)]
        self.assertEqual(start.game_reason(self.task), start.UNCLEAR)


class StartupNoticeTests(unittest.TestCase):
    def test_only_timed_start_skips_update_source_and_version_page(self):
        try:
            from PySide6.QtWidgets import QApplication, QWidget
            from src.preview import Preview
        except ImportError:
            self.skipTest('需要 OK 和 Qt')
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        app = QApplication.instance() or QApplication([])
        windows = NS(install_auto_connect=Mock(), install_game_start=Mock())
        with patch.dict(sys.modules, {'src.windows': windows}), patch('src.update_notice.install') as update, \
                patch('src.preview.PendingWatch'), patch('src.log_overlay.install'), patch('src.axis_overlay.install'), \
                patch('ok.core.events.communicate'):
            for timed in (True, False):
                window = QWidget()
                self.addCleanup(window.deleteLater)
                window.config = {'oksp_timer_trigger': '05:30'} if timed else {}
                checks = window._start_background_checks = Mock()
                notice = window.show_startup_version_change_notice = Mock()
                Preview(None).on_show_main_window(window)
                window._start_background_checks()
                window.show_startup_version_change_notice()
                self.assertEqual((checks.called, notice.called), (not timed, not timed))
                update.assert_called_with(window)
            app.processEvents()
