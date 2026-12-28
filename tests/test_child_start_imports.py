"""检查启动、标题和子会话输入的依赖方向，不连接游戏。"""
import ast
import subprocess
import sys
import unittest

from tests.test_architecture import ROOT, imports, under


class ChildStartImports(unittest.TestCase):
    def test_start_and_title_do_not_load_host_adapter(self):
        code = """
import sys
from src import child_session_transport, child_title, child_start
for name in ('src.child_session_runtime', 'src.monthly_card', 'ok', 'PySide6', 'numpy', 'cv2'):
    assert name not in sys.modules, name
"""
        result = subprocess.run([sys.executable, '-B', '-S', '-c', code], cwd=ROOT,
                                capture_output=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_no_reverse_imports_in_handlers(self):
        for module, blocked in (
            ('child_start', ('src.child_session_runtime',)),
            ('child_title', ('src.child_session_runtime', 'src.child_start')),
            ('child_session_transport', ('src.child_session_runtime', 'src.child_start', 'src.child_title')),
        ):
            tree = ast.parse((ROOT / 'src' / (module + '.py')).read_bytes())
            for line, target in imports(tree, 'src'):
                self.assertFalse(under(target, *blocked), f'{module}:{line} -> {target}')

    def test_old_entry_points_keep_exception_and_transport_identity(self):
        from src import child_session_runtime as host, child_session_transport as transport, child_start, child_title
        for name in ('InputNotSent', 'InputUnclear', 'AgentChanged', '_send_once', '_ready_connection', '_send_release'):
            self.assertIs(getattr(host, name), getattr(transport, name))
        self.assertTrue(issubclass(child_start.StartStopped, host.InputNotSent))
        self.assertTrue(issubclass(host.DriverRetired, host.InputNotSent))
        self.assertIs(child_start.launch, child_title.launch)
        self.assertIs(child_title._task_needs_title_entry, host._task_needs_title_entry)
