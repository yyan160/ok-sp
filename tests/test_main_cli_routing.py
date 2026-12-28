"""main() 的命令行到启动配置路由。

用假 src.windows / pyappify 隔离平台依赖，Linux 也能运行；
只核对选中了哪个配置工厂和参数消费结果，不连接游戏、不弹窗。
"""
import ctypes
import os
import runpy
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import main
from src.config import MANUAL_TASKS

MANUAL = [name for _, name in MANUAL_TASKS]
FACTORIES = ('choose', 'game_config', 'connect_child_session')


def _config(route):
    # 与 build_config 一致：普通入口给出八项手动任务，register_tasks 只按 --combat/--activities 收窄。
    return {'route': route, 'onetime_tasks': [list(item) for item in MANUAL_TASKS]}


class MainCliRoutingTest(unittest.TestCase):
    def setUp(self):
        self.windows = types.ModuleType('src.windows')
        for name in FACTORIES:
            setattr(self.windows, name, Mock(side_effect=lambda route=name, **kw: _config(route)))
        pyappify = types.ModuleType('pyappify')
        pyappify.is_package_install = Mock(return_value=False)
        self.enterContext(patch.dict(sys.modules, {
            'src.windows': self.windows, 'pyappify': pyappify}))
        self.enterContext(patch.object(os, 'chdir'))

    def run_main(self, args, *, platform='linux', env='', admin=None):
        """返回 (路由, 任务名, 留给 OK 的参数, 提权替身)；同时核对只调用了一个配置工厂。"""
        create, admin = Mock(), admin or Mock()
        for name in FACTORIES:
            getattr(self.windows, name).reset_mock()
        with patch.object(sys, 'argv', ['main.py', *args]), patch.object(sys, 'platform', platform), \
                patch.dict(os.environ, {'OK_SP_GAME_EXE': env}), \
                patch.object(main, 'create_app', create), patch.object(main, 'ensure_task_admin', admin), \
                patch.object(main, 'config_from_env', Mock(side_effect=lambda: _config('env'))):
            main.main()
            rest = sys.argv[1:]
        config = create.call_args.args[0]
        create.return_value.start.assert_called_once_with()
        called = [name for name in FACTORIES if getattr(self.windows, name).called]
        self.assertEqual(called, [] if config['route'] == 'env' else [config['route']])
        return config['route'], [name for _, name in config['onetime_tasks']], rest, admin

    def test_routes_and_arguments_left_for_ok(self):
        combat, activities = ['CombatTask', 'GachaTask'], ['CoffeeTask', 'CoffeeIdleTask', 'VineTask', 'GachaTask']  # 「抽卡总结」页一直在
        for args, route, tasks, rest in (
                ([], 'game_config', ['LauncherTask', *MANUAL], []),
                (['-e'], 'game_config', ['LauncherTask', *MANUAL], ['-e']),
                (['-h'], 'game_config', ['LauncherTask', *MANUAL], ['-h']),
                (['--headless'], 'game_config', ['LauncherTask', *MANUAL], ['--headless']),
                (['--unknown', 'x'], 'game_config', ['LauncherTask', *MANUAL], ['--unknown', 'x']),
                (['--combat'], 'game_config', [*combat, 'LauncherTask'], []),
                (['--activities'], 'game_config', [*activities, 'LauncherTask'], []),
                (['--combat', '--combat'], 'game_config', [*combat, 'LauncherTask'], []),
                (['--tools'], 'choose', MANUAL, []),
                (['--tools', '--combat'], 'choose', MANUAL, []),
                (['-t', '1', '-e'], 'game_config', ['LauncherTask', *MANUAL], ['-t', '1', '-e']),
                (['-h', '-t', '6', '-e'], 'game_config', ['LauncherTask', *MANUAL], ['-h', '-e', '--task', 'CombatTask']),
                (['-t', 'VineTask'], 'game_config', ['LauncherTask', *MANUAL], ['-t', 'VineTask']),
                (['--combat', '-t', '1'], 'game_config', [*combat, 'LauncherTask'], ['-t', '1']),
                (['--activities', '-t', '2'], 'game_config', [*activities, 'LauncherTask'], ['--task', 'VineTask']),
        ):
            # --no-child-session 目前与默认入口相同，放在哪里、出现几次都不改变结果。
            for extra in (args, ['--no-child-session', *args], ['--no-child-session', *args, '--no-child-session']):
                with self.subTest(args=extra):
                    self.assertEqual(self.run_main(extra)[:3], (route, tasks, rest))
        self.run_main(['--tools'])
        self.windows.choose.assert_called_once_with(tools=True)

    def test_diagnostic_environment_ignores_task_filters(self):
        self.assertEqual(self.run_main(['--combat', '--no-child-session'], env='x.exe')[:3], ('env', MANUAL, []))

    def test_legacy_task_numbers(self):
        for number, name in ((3, 'CoffeeTask'), (4, 'VineTask'), (6, 'CombatTask'),
                             (7, 'TrainingTask'), (8, 'HotelTask')):
            with self.subTest(number=number):
                self.assertEqual(self.run_main(['-t', str(number)])[:3],
                                 ('game_config', ['LauncherTask', *MANUAL], ['--task', name]))

    def test_child_session_route_never_elevates_the_host(self):
        for args, tasks, rest in (([], MANUAL, []), (['--activities'], ['CoffeeTask', 'CoffeeIdleTask', 'VineTask', 'GachaTask'], []),
                                  (['-t', '6'], MANUAL, ['--task', 'CombatTask'])):
            with self.subTest(args=args):
                *result, admin = self.run_main(['--child-session', *args], platform='win32')
                self.assertEqual(result, ['connect_child_session', tasks, rest])
                admin.assert_not_called()

    def test_refused_before_any_route_or_elevation(self):
        for args, message in (
                (['-t', '2'], '独立地产入口已移除'), (['-t', '5'], '骑术任务已移除'),
                (['--no-child-session', '-t', '2'], '独立地产入口已移除'),
                (['--activities', '-t', '3'], '骑术任务已移除'),
                (['--child-session', '-t', 'GameEstateTask'], '独立地产入口已移除'),
                (['--child-session', '--no-child-session'], '不能同时使用'),
                (['--no-child-session', '-t', '1', '--child-session'], '不能同时使用'),
                (['--child-session', '--tools'], '只读诊断入口'),
                (['--child-session', '-h'], '需要图形界面'), (['--child-session', '--headless'], '需要图形界面')):
            admin = Mock()
            with self.subTest(args=args), self.assertRaisesRegex(RuntimeError, message):
                self.run_main(args, platform='win32', admin=admin)
            admin.assert_not_called()
            for factory in (getattr(self.windows, name) for name in FACTORIES):
                factory.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, '只读诊断入口'):
            self.run_main(['--child-session'], env='x.exe')

    def test_only_tasks_elevate(self):
        for args in ([], ['--combat'], ['--activities'], ['-h'], ['--tools'], ['--no-child-session']):
            with self.subTest(args=args):
                self.run_main(args, platform='win32')[3].assert_not_called()

    def test_elevated_process_gets_original_arguments_and_same_result(self):
        """真实的 ensure_task_admin 配假 win32：提权进程用收到的参数再跑一遍，结果须与未提权时相同。"""
        for args in (['--combat', '-t', '1', '-e'], ['--activities', '-h', '-t', '2'],
                     ['--no-child-session', '-t', '6'], ['-t', '自动战斗（单场测试）', '-e']):
            shell = Mock()
            shell.ShellExecuteEx.return_value = {'hProcess': Mock()}
            process = Mock(GetExitCodeProcess=Mock(return_value=7))
            com = types.ModuleType('win32com.shell')
            com.shell, com.shellcon = shell, Mock()
            event = Mock()
            fakes = {'win32event': event, 'win32process': process,
                     'win32com': types.ModuleType('win32com'), 'win32com.shell': com}
            windll = Mock()
            windll.shell32.IsUserAnAdmin.return_value = 0
            with self.subTest(args=args), patch.dict(sys.modules, fakes), \
                    patch.object(ctypes, 'windll', windll, create=True):
                with self.assertRaises(SystemExit) as stopped:
                    self.run_main(args, platform='win32', admin=main.ensure_task_admin)
                self.assertEqual(stopped.exception.code, 7)
                self.windows.game_config.assert_not_called()
                script = str(Path(main.__file__).resolve())
                sent = shell.ShellExecuteEx.call_args.kwargs
                self.assertEqual(sent['lpParameters'], subprocess.list2cmdline([script, *args]))
                self.assertEqual((sent['lpVerb'], sent['lpFile'], sent['fMask']),
                                 ('runas', sys.executable, com.shellcon.SEE_MASK_NOCLOSEPROCESS))
                # 等提权进程结束后才取退出码。
                handle = shell.ShellExecuteEx.return_value['hProcess']
                event.WaitForSingleObject.assert_called_once_with(handle, event.INFINITE)
                windll.shell32.IsUserAnAdmin.return_value = 1
                elevated = self.run_main(args, platform='win32', admin=main.ensure_task_admin)[:3]
            self.assertEqual(elevated, self.run_main(args)[:3])

    def test_startup_failure_shows_a_box_only_with_a_screen(self):
        for args, boxes in ((['-t', '2'], 1), (['-h', '-t', '2'], 0), (['-t', '2', '--headless'], 0)):
            windll = Mock()
            with self.subTest(args=args), patch.object(sys, 'argv', ['main.py', *args]), \
                    patch.object(ctypes, 'windll', windll, create=True), \
                    patch.dict(os.environ, {'OK_SP_GAME_EXE': ''}), \
                    patch.object(Path, 'mkdir'), patch.object(Path, 'write_text') as log:
                with self.assertRaisesRegex(RuntimeError, '独立地产入口已移除'):
                    runpy.run_path(main.__file__, run_name='__main__')
                self.assertEqual(windll.user32.MessageBoxW.call_count, boxes)
                self.assertIn('独立地产入口已移除', log.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
