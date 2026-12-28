"""用全新解释器检查咖啡测试替身的清理，不依赖测试发现顺序。"""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


def _check_fixture():
    from types import ModuleType
    from src import tasks
    from tests.test_failure_messages import CoffeeRunTests

    class Probe(CoffeeRunTests):
        def runTest(self):
            from fixture_probe import shared
            self.shared = shared

    keys = ('ok', 'ok.ui.qt.kit', 'src.tasks.BaseSPTask')

    def exercise():
        missing = object()
        previous = {key: sys.modules.get(key, missing) for key in keys}
        base = getattr(tasks, 'BaseSPTask', missing)
        case = Probe()
        case.debug()
        # 清理后重新按完整路径取对象，不能生成第二份模块或单例。
        from fixture_probe.shared import DEFAULT
        from fixture_probe import shared
        case.assertIs(case.shared, shared)
        case.assertIs(case.shared.DEFAULT, DEFAULT)
        for key, original in previous.items():
            case.assertIs(sys.modules.get(key, missing), original)
        case.assertIs(getattr(tasks, 'BaseSPTask', missing), base)

    sys.path.insert(0, sys.argv[1])
    exercise()

    # 原来已经加载的模块和父包属性也必须还原。
    for name in keys:
        sys.modules[name] = ModuleType(name)
    tasks.BaseSPTask = sys.modules['src.tasks.BaseSPTask']
    exercise()


class ActivityModuleIsolationTests(unittest.TestCase):
    def test_coffee_fixture_preserves_module_identity(self):
        # 临时包走真实导入流程，只在子进程可见，避免其他用例预先加载被测模块。
        code = 'from tests.test_activity_module_isolation import _check_fixture; _check_fixture()'
        with TemporaryDirectory() as folder:
            package = Path(folder) / 'fixture_probe'
            package.mkdir()
            (package / '__init__.py').touch()
            (package / 'shared.py').write_text('DEFAULT = object()\n', encoding='utf-8')
            check = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code, folder],
                                   cwd=Path(__file__).resolve().parents[1],
                                   capture_output=True, encoding='utf-8', timeout=30)
        self.assertEqual(check.returncode, 0, check.stderr)
