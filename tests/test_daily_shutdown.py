from threading import Event
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch
from main import apply_daily_startup
from src.daily_shutdown import finish_daily
from src.daily_flow.contracts import ModuleResult, ModuleStatus
from src.daily_flow.report import DailyReport, insert_skipped
from src import game_start
from tests.test_close_launcher import FakeProc, CN_MAIN, CN2_MAIN, CN_WEB, _bound, _session_map


class DailyStartupTests(TestCase):
    def setUp(self):
        hotkey = patch('win32api.GetAsyncKeyState', return_value=0)
        self.key_state = hotkey.start()
        self.addCleanup(hotkey.stop)

    def test_normal_gui_only(self):
        options = {'启动助手后自动运行一键日常': True}
        app = NS(global_config=NS(get_config=lambda name: options))
        cfg = dict(oksp_start_from_ui=True, onetime_tasks=[('daily', 'DailyUnifiedTask')])
        for args, config in [
            ({'task': 'HotelTask'}, cfg),
            ({'headless': True}, cfg),
            ({}, dict(cfg, child_session=True)),
            ({}, dict(cfg, onetime_tasks=[])),
            ({}, {}),
        ]:
            app.args = args.copy()
            apply_daily_startup(app, config)
            self.assertEqual(args, app.args)
        app.args = {'task': 0}
        apply_daily_startup(app, cfg)
        self.assertEqual(app.args['task'], 'DailyUnifiedTask')
        options.clear()
        app.args = {}
        apply_daily_startup(app, cfg)
        self.assertFalse(app.args)

    def test_shutdown_keeps_own_and_unreadable_launcher_provenance(self):
        from src.daily_shutdown import shutdown_bound_game

        bound = dict(_bound(pid=123, ctime=900.0), hwnd=42)
        history = FakeProc(10, 'EpicWebHelper.exe', CN_WEB, create_time=700.0, parents=(999,))
        unproven = FakeProc(11, 'SilverPalaceLauncherCN.exe', CN_MAIN, create_time=901.0, parents=(999,))
        unreadable = FakeProc(12, 'SilverPalaceLauncherCN.exe', CN_MAIN, create_time=850.0)
        eligible = FakeProc(13, 'SilverPalaceLauncherCN.exe', CN_MAIN, create_time=850.0)
        other = FakeProc(14, 'SilverPalaceLauncherCN.exe', CN2_MAIN, create_time=850.0)
        game = FakeProc(123, game_start.GAME_EXE, bound['game_path'], create_time=900.0)
        processes = [history, unproven, unreadable, eligible, other, game]
        current = NS(enabled=True, start_time=object())
        app = NS(executor=NS(current_task=current, onetime_tasks=[current], exit_event=Event()))

        def cleanup(**kwargs):
            return game_start.kill_official_launchers(
                process_iter=lambda: processes, session_of=_session_map(processes), self_pid=999, **kwargs)

        with patch.object(unreadable, 'parents', side_effect=OSError('access denied')), patch(
            'src.daily_shutdown.capture_daily_game', return_value=bound
        ), patch('src.daily_shutdown.close_launcher_enabled', return_value=True), patch(
            'src.daily_shutdown.kill_official_launchers', side_effect=cleanup
        ), patch('psutil.Process') as proc, patch('src.daily_shutdown.time.sleep'), patch(
            'ok.core.events.communicate.quit.emit'
        ) as quit:
            proc.return_value.create_time.return_value = bound['create_time']
            shutdown_bound_game(app, bound)
            for name, protected in [('historical own process', history),
                                    ('unproven new own process', unproven),
                                    ('unreadable ancestors', unreadable),
                                    ('other installation', other)]:
                with self.subTest(protected=name):
                    self.assertFalse(protected.killed)
            self.assertTrue(eligible.killed)
            self.assertFalse(game.killed)
            proc.return_value.kill.assert_called_once_with()
            proc.return_value.wait.assert_called_once_with(timeout=5)
            quit.assert_called_once_with()

    def _standalone_shutdown(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from ok import og
        from src import windows
        from src.config import GAME_CLASS, GAME_EXE
        from src.daily_shutdown import SWITCH, capture_daily_game

        folder = Path(self.enterContext(TemporaryDirectory())) / 'TapTap' / 'Silver Palace'
        game = folder / 'SilverPalace' / 'Binaries' / 'Win64' / GAME_EXE
        game.parent.mkdir(parents=True)
        game.touch()
        self.assertFalse(game_start._launcher_root_from_game(str(game)))
        window = NS(hwnd=42)
        self.enterContext(patch.object(og, 'device_manager', NS(hwnd_window=window)))
        self.enterContext(patch.object(windows.win32gui, 'IsWindow', return_value=True))
        self.enterContext(patch.object(windows.win32gui, 'GetWindowText', return_value='SilverPalace '))
        self.enterContext(patch.object(windows.win32gui, 'GetClassName', return_value=GAME_CLASS))
        self.enterContext(patch.object(windows.win32process, 'GetWindowThreadProcessId', return_value=(1, 123)))
        self.enterContext(patch.object(game_start, '_default_session_of', return_value=1))
        process = self.enterContext(patch('psutil.Process')).return_value
        process.exe.return_value = str(game)
        process.create_time.return_value = 100.0
        current = NS(enabled=True, start_time=object())
        app = NS(global_config=NS(get_config=lambda key: {SWITCH: True}),
                 executor=NS(current_task=current, onetime_tasks=[current], exit_event=Event()))
        return app, window, process, capture_daily_game(app)

    def test_bound_game_without_native_launcher_only_closes_game(self):
        from src import windows
        from src.daily_shutdown import shutdown_bound_game

        app, _, process, bound = self._standalone_shutdown()
        self.assertIsNotNone(bound)
        # 原来的启动器收尾与日常检查点仍要求核实安装归属。
        self.assertIsNone(windows._capture_bound_game_info())
        with patch('src.daily_shutdown.kill_official_launchers') as launcher, patch(
            'ok.core.events.communicate.quit.emit'
        ) as quit:
            for enabled in (False, True):
                with self.subTest(close_launcher=enabled), patch(
                    'src.daily_shutdown.close_launcher_enabled', return_value=enabled
                ):
                    shutdown_bound_game(app, bound)
                    process.kill.assert_called_once_with()
                    process.wait.assert_called_once_with(timeout=5)
                    quit.assert_called_once_with()
                    launcher.assert_not_called()
                    process.reset_mock()
                    quit.reset_mock()

    def test_standalone_game_rejects_replaced_hwnd_or_foreign_session_or_exe(self):
        from src.daily_shutdown import capture_daily_game, shutdown_bound_game

        app, window, process, bound = self._standalone_shutdown()
        self.assertIsNotNone(bound)
        with patch('src.daily_shutdown.kill_official_launchers') as launcher, patch(
            'ok.core.events.communicate.quit.emit'
        ) as quit:
            window.hwnd += 1  # 即便 PID、创建时间没变，另一扇窗口也不属于本轮。
            shutdown_bound_game(app, bound)
            process.kill.assert_not_called()
            launcher.assert_not_called()
            quit.assert_not_called()
        window.hwnd -= 1
        with patch.object(game_start, '_default_session_of', side_effect=[2, 1]):
            self.assertIsNone(capture_daily_game(app))
        with patch('win32gui.GetClassName', return_value='OtherWindow'):
            self.assertIsNone(capture_daily_game(app))
        with patch('win32gui.GetWindowText', return_value='Other Title'):
            self.assertIsNone(capture_daily_game(app))
        process.exe.return_value = r'D:\Unrelated\App.exe'
        self.assertIsNone(capture_daily_game(app))

    def test_only_launcher_cleanup_requires_matching_root(self):
        from src.daily_shutdown import _bound_matches

        app = NS()
        bound = dict(_bound(), hwnd=42)
        with patch('src.daily_shutdown.capture_daily_game', return_value=dict(bound, launcher_root='')):
            self.assertTrue(_bound_matches(app, bound))
            self.assertFalse(_bound_matches(app, bound, check_launcher=True))

    def test_order_and_incomplete_or_changed_game(self):
        current = NS(enabled=True, start_time=object())
        og = NS(executor=NS(current_task=current, onetime_tasks=[current], exit_event=Event()))
        events = []
        bound = dict(_bound(pid=123, ctime=100.0), hwnd=42)
        report = DailyReport.create().finish('completed')
        report.modules.append(ModuleResult('mail', ModuleStatus.COMPLETED))
        with patch('src.daily_shutdown.capture_daily_game', return_value=bound) as capture, patch(
            'src.daily_shutdown.close_launcher_enabled', return_value=True
        ), patch(
            'src.daily_shutdown.kill_official_launchers', side_effect=lambda **kw: events.append('launcher')
        ), patch(
            'psutil.Process'
        ) as proc, patch(
            'src.daily_shutdown.time.sleep'
        ), patch(
            'ok.core.events.communicate.quit.emit', side_effect=lambda: events.append('quit')
        ):
            proc.return_value.create_time.return_value = 100.0
            proc.return_value.kill.side_effect = lambda: events.append('game')
            proc.return_value.wait.side_effect = lambda **kw: events.append('wait')
            for status in ('failed', 'partial', 'timed_out', 'uncertain', 'not_authorized', 'busy'):
                finish_daily(og, bound, DailyReport.create().finish(status))
            report.pending = True
            finish_daily(og, bound, report)
            report.pending = False
            report.round_stopped = True
            finish_daily(og, bound, report)
            report.round_stopped = False
            capture.return_value = None
            finish_daily(og, bound, report)
            self.assertEqual(events, [])
            capture.return_value = bound
            finish_daily(og, bound, report)
            self.assertEqual(events, ['launcher', 'launcher', 'game', 'wait', 'quit'])

    def test_queued_or_cancelled_task_keeps_game(self):
        from src.daily_shutdown import _run_guard

        current = NS(enabled=True, start_time=object())
        executor = NS(current_task=current, onetime_tasks=[current], exit_event=Event())
        og = NS(executor=executor)
        active = _run_guard(og)
        self.assertTrue(active())
        executor.onetime_tasks.append(NS(enabled=True))
        self.assertFalse(active())
        executor.onetime_tasks.pop()
        current.enabled = False
        self.assertFalse(active())
        current.enabled = True
        current.paused = True
        self.assertFalse(active())
        current.paused = False
        executor.paused = True
        self.assertFalse(active())
        executor.paused = False
        executor.exit_event.set()
        self.assertFalse(active())

    def test_final_incomplete_modules_keep_game_and_launcher(self):
        report = DailyReport.create().finish('completed')
        report.modules.append(ModuleResult('mail', ModuleStatus.COMPLETED))
        # build_modules 的未授权选中项在编排器已汇总完成之后插入。
        insert_skipped(report, ModuleResult('training', ModuleStatus.NOT_AUTHORIZED), 20, {'mail': 10})
        with patch('src.daily_shutdown.shutdown_bound_game') as shutdown:
            finish_daily(NS(), {'pid': 7}, report)
            shutdown.assert_not_called()
            self.assertEqual(report.overall_status, 'partial')
            for status in (ModuleStatus.PENDING, ModuleStatus.PARTIAL, ModuleStatus.UNCERTAIN):
                with self.subTest(status=status):
                    report.modules[-1] = ModuleResult('training', status)
                    report.finish('completed')
                    finish_daily(NS(), {'pid': 7}, report)
                    shutdown.assert_not_called()
                    self.assertEqual(report.overall_status, 'partial')
            # 补领已完成的同一项目以最后一次结果为准，保留正常冷却中/无可领的退出。
            report.modules.append(ModuleResult('training', ModuleStatus.SKIPPED_NO_WORK))
            report.finish('completed')
            report.waiting_review = True
            finish_daily(NS(), {'pid': 7}, report)
            shutdown.assert_not_called()
            report.waiting_review = False
            report.rechecked = True
            finish_daily(NS(), {'pid': 7}, report)
            shutdown.assert_called_once()
            self.assertEqual(report.overall_status, 'completed')
            empty = DailyReport.create().finish('completed')
            finish_daily(NS(), {'pid': 7}, empty)
            shutdown.assert_called_once()
            self.assertEqual(empty.overall_status, 'no_work')

    def test_wait_rechecks_run_before_quitting_without_a_live_window(self):
        from src.daily_flow.player_input import remember_f10

        def replace_task(app, task):
            app.executor.current_task = app.executor.onetime_tasks[0] = NS(**vars(task))

        changes = {
            'unchanged': lambda app, task: None,
            'queued': lambda app, task: app.executor.onetime_tasks.append(NS(enabled=True)),
            'cancelled': lambda app, task: setattr(task, 'enabled', False),
            'short F10': lambda app, task: remember_f10(task, task.start_time),
            'new executor': lambda app, task: setattr(app, 'executor', NS(**vars(app.executor))),
            'new task': replace_task,
            'new round': lambda app, task: setattr(task, 'start_time', object()),
            'executor stopped': lambda app, task: app.executor.exit_event.set(),
        }
        bound = dict(_bound(pid=123, ctime=100.0), hwnd=42, launcher_root=None)
        for name, change in changes.items():
            with self.subTest(change=name), patch(
                'src.daily_shutdown.capture_daily_game', return_value=bound
            ) as capture, patch('psutil.Process') as process, patch(
                'ok.core.events.communicate.quit.emit'
            ) as quit:
                task = NS(enabled=True, start_time=object())
                app = NS(executor=NS(current_task=task, onetime_tasks=[task], exit_event=Event()))
                report = DailyReport.create().finish('completed')
                report.modules.append(ModuleResult('mail', ModuleStatus.COMPLETED))
                game = process.return_value
                game.create_time.return_value = bound['create_time']

                def wait(*, timeout):
                    capture.reset_mock()
                    capture.return_value = None  # 游戏和对应窗口已经退出。
                    change(app, task)

                game.wait.side_effect = wait
                finish_daily(app, bound, report)
                game.kill.assert_called_once_with()
                game.wait.assert_called_once_with(timeout=5)
                capture.assert_not_called()
                if name == 'unchanged':
                    quit.assert_called_once_with()
                else:
                    quit.assert_not_called()

    def test_f10_short_press_during_launcher_cleanup_never_closes_game(self):
        current = NS(enabled=True, start_time=object())
        og = NS(executor=NS(current_task=current, onetime_tasks=[current], exit_event=Event()))
        bound = dict(_bound(pid=123, ctime=100.0), hwnd=42)
        report = DailyReport.create().finish('completed')
        report.modules.append(ModuleResult('mail', ModuleStatus.COMPLETED))
        with patch('src.daily_shutdown.capture_daily_game', return_value=bound), patch(
            'src.daily_shutdown.close_launcher_enabled', return_value=True
        ), patch('src.daily_shutdown.kill_official_launchers') as kill_launcher, patch(
            'psutil.Process'
        ) as proc, patch('src.daily_shutdown.time.sleep') as sleep, patch(
            'ok.core.events.communicate.quit.emit'
        ) as quit:
            proc.return_value.create_time.return_value = 100.0
            # 350ms 间隔中按下又松开。真实常驻任务会记录当前轮次的 F10。
            sleep.side_effect = lambda _: setattr(current, '_f10_run', current.start_time)
            finish_daily(og, bound, report)
            kill_launcher.assert_called_once()
            proc.return_value.kill.assert_not_called()
            quit.assert_not_called()

    def test_f10_seen_inside_launcher_callback_remains_cancelled(self):
        current = NS(enabled=True, start_time=object())
        og = NS(executor=NS(current_task=current, onetime_tasks=[current], exit_event=Event()))
        bound = dict(_bound(pid=123, ctime=100.0), hwnd=42)
        report = DailyReport.create().finish('completed')
        report.modules.append(ModuleResult('mail', ModuleStatus.COMPLETED))
        checked = []

        def launcher(**kwargs):
            current._f10_run = current.start_time
            # 取消回调不能消费主线的本轮 F10 锁存；后续关闭仍保持取消。
            checked.append(kwargs['cancelled']())
            checked.append(kwargs['cancelled']())
            return []

        with patch('src.daily_shutdown.capture_daily_game', return_value=bound), patch(
            'src.daily_shutdown.close_launcher_enabled', return_value=True
        ), patch('src.daily_shutdown.kill_official_launchers', side_effect=launcher), patch(
            'psutil.Process'
        ) as proc, patch('src.daily_shutdown.time.sleep'), patch(
            'ok.core.events.communicate.quit.emit'
        ) as quit:
            proc.return_value.create_time.return_value = 100.0
            finish_daily(og, bound, report)
            self.assertEqual(checked, [True, True])
            from src.daily_flow.player_input import stopped_by_f10
            self.assertTrue(stopped_by_f10(current))
            self.assertTrue(stopped_by_f10(current))
            proc.return_value.kill.assert_not_called()
            quit.assert_not_called()

    def test_f10_already_held_never_closes_game(self):
        current = NS(enabled=True, start_time=object())
        og = NS(executor=NS(current_task=current, onetime_tasks=[current], exit_event=Event()))
        bound = dict(_bound(pid=123, ctime=100.0), hwnd=42)
        report = DailyReport.create().finish('completed')
        report.modules.append(ModuleResult('mail', ModuleStatus.COMPLETED))
        self.key_state.return_value = 0x8000
        with patch('src.daily_shutdown.capture_daily_game', return_value=bound), patch(
            'src.daily_shutdown.close_launcher_enabled', return_value=False
        ), patch('src.daily_shutdown.kill_official_launchers') as kill_launcher, patch(
            'psutil.Process'
        ) as proc, patch('ok.core.events.communicate.quit.emit') as quit:
            proc.return_value.create_time.return_value = 100.0
            finish_daily(og, bound, report)
            kill_launcher.assert_not_called()
            proc.return_value.kill.assert_not_called()
            quit.assert_not_called()
