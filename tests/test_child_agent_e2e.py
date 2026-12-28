"""在独立进程中运行 tests/child_agent_e2e.py，避免它替换的 win32、pynput 模块影响其他测试。"""
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path


@unittest.skipUnless(importlib.util.find_spec('ok') and importlib.util.find_spec('psutil'), '需要 ok-script 与 psutil')
class ChildAgentEndToEndTests(unittest.TestCase):
    def test_real_client_and_agent_code(self):
        result = subprocess.run([sys.executable, '-X', 'utf8', '-m', 'unittest', 'tests.child_agent_e2e'],
                                cwd=Path(__file__).resolve().parents[1], stdin=subprocess.DEVNULL,
                                capture_output=True, encoding='utf-8', errors='replace', timeout=240)
        self.assertEqual(result.returncode, 0, result.stderr[-6000:])


if __name__ == '__main__':
    unittest.main()
