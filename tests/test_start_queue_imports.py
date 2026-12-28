"""普通队列和租约查询不应启动子会话或加载输入流程。"""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest

from src import start_queue


class QueueBoundaryTests(unittest.TestCase):
    def test_child_session_uses_the_same_queue_filter(self):
        from src import child_session_runtime
        self.assertIs(child_session_runtime._onetime_tasks, start_queue.onetime_tasks)

    def test_busy_in_a_clean_interpreter_only_needs_queue_and_lease_state(self):
        code = """
import sys
from types import SimpleNamespace
from src import start_queue
from src.daily_flow.window_lease import acquire_window_lease

idle = SimpleNamespace(enabled=False)
executor = SimpleNamespace(current_task=idle, onetime_tasks=[])
assert not start_queue.onetime_active(executor)
assert not start_queue.busy(executor)
with acquire_window_lease():
    assert start_queue.busy(executor)
assert not start_queue.busy(executor)
for name in ('src.child_session_runtime', 'src.child_start', 'src.child_title', 'src.daily_flow.actions',
             'src.daily_flow.journal', 'ok', 'PySide6', 'win32api'):
    assert name not in sys.modules, name
"""
        result = subprocess.run([sys.executable, '-S', '-B', '-c', code], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, encoding='utf-8', errors='replace', timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pending_and_running_keep_identity_and_queue_order(self):
        same_value = SimpleNamespace(enabled=False)
        current = SimpleNamespace(enabled=False)
        queued = SimpleNamespace(enabled=True)
        executor = SimpleNamespace(current_task=current, onetime_tasks=[same_value, queued, current])
        selected = start_queue.onetime_tasks(executor)
        self.assertEqual(len(selected), 2)
        self.assertIs(selected[0], queued)
        self.assertIs(selected[1], current)
        queued.enabled = False
        self.assertTrue(start_queue.onetime_active(executor))
        executor.onetime_tasks = [same_value]
        self.assertFalse(start_queue.onetime_active(executor))
        self.assertFalse(start_queue.busy(None))
        executor.current_job = object()
        self.assertTrue(start_queue.busy(executor))
