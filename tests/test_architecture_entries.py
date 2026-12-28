"""在全新解释器中交换任务登记/动态分派顺序；不加载 GUI、游戏或第三方框架。"""
from pathlib import Path
import subprocess
import sys
import unittest


def probe(order):
    from unittest.mock import call, patch, sentinel
    check = unittest.TestCase()
    forbidden = ('ok', 'PySide6', 'src.tasks', 'src.windows', 'src.daily_flow.modules')
    attempted = []

    class NoRuntime:
        def find_spec(self, fullname, path=None, target=None):
            if any(fullname == n or fullname.startswith(n + '.') for n in forbidden):
                attempted.append(fullname)
                raise AssertionError('不应加载运行时：' + fullname)

    def registration():
        import main
        from src.config import build_config
        cfg = build_config('test.exe')
        main.register_tasks(cfg, activities=True)
        tasks = {name for _, name in cfg['onetime_tasks']}
        check.assertIn('CoffeeTask', tasks)
        check.assertIn('VineTask', tasks)
        check.assertNotIn('HotelTask', tasks)
        args = ['-t', '2']
        main.resolve_task_args(args, activities=True)
        check.assertEqual(args, ['--task', 'VineTask'])

    def dispatch():
        from src.daily_flow import activity_catalog
        # 仅截住具体模块加载。使用真实登记项与两个实际分派方法，不打开游戏。
        for name in ('coffee', 'vine'):
            activity = activity_catalog.ACTIVITIES[name]
            with patch.object(activity_catalog, 'import_module', return_value=sentinel.module) as load:
                check.assertIs(activity.load_navigation(), sentinel.module)
                check.assertIs(activity.load_reward(), sentinel.module)
                base = 'src.daily_flow.modules.' + name
                check.assertEqual(load.call_args_list, [call(base + '_nav'), call(base + '_reward')])

    sys.meta_path.insert(0, NoRuntime())
    for name in order:
        {'register': registration, 'dispatch': dispatch}[name]()
    check.assertFalse(attempted)


class ArchitectureEntryTests(unittest.TestCase):
    def test_registration_and_dispatch_in_both_cold_start_orders(self):
        root = Path(__file__).resolve().parents[1]
        code = 'import sys; from tests.test_architecture_entries import probe; probe(sys.argv[1:])'
        for order in (('register', 'dispatch'), ('dispatch', 'register')):
            with self.subTest(order=order):
                result = subprocess.run([sys.executable, '-B', '-S', '-X', 'utf8', '-c', code, *order],
                                        cwd=root, capture_output=True, encoding='utf-8', timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
