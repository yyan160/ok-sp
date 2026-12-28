"""Offline regressions for the neutral launcher reader; no session or input."""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from src import launcher_readonly as reader


class LauncherReadonlyTests(unittest.TestCase):
    def test_import_does_not_load_host_or_session(self):
        code = (
            "import sys; from src import launcher_readonly; "
            "assert not any(n in sys.modules for n in "
            "('src.child_session_agent', 'src.child_session_runtime', "
            "'ok', 'win32gui', 'comtypes', 'PySide6'))"
        )
        subprocess.run([sys.executable, '-B', '-c', code], check=True,
                       cwd=Path(__file__).resolve().parents[1])

    def test_host_readonly_import_breaks_the_agent_dependency(self):
        code = (
            "import sys; from src import game_start, launcher_check; "
            "assert not any(n in sys.modules for n in "
            "('src.child_session_agent', 'src.child_session_runtime', "
            "'ok', 'win32gui', 'comtypes', 'PySide6'))"
        )
        subprocess.run([sys.executable, '-B', '-c', code], check=True,
                       cwd=Path(__file__).resolve().parents[1])

    def test_host_reexports_and_readonly_calls_share_the_same_module(self):
        from src import child_session_agent, game_start, launcher_check
        self.assertEqual(reader.LAUNCHER_TITLE, "\u767d\u94f6\u4e4b\u57ce")
        self.assertEqual(reader.LAUNCHER_EXES, {"silverpalacelaunchercn.exe", "silverpalacelauncherglobal.exe",
                                                "launcher.exe"})
        self.assertIs(game_start._global_install, reader.global_install)
        for consumer in (child_session_agent, game_start, launcher_check):
            self.assertIs(consumer.LAUNCHER_EXES, reader.LAUNCHER_EXES)
            self.assertEqual(consumer.LAUNCHER_TITLE, reader.LAUNCHER_TITLE)
        self.assertIs(child_session_agent._launcher_button_status, reader.launcher_button_status)
        self.assertIs(child_session_agent._launcher_button_center, reader.launcher_button_center)
        self.assertIs(game_start.launcher_button_status, reader.launcher_button_status)
        self.assertIs(game_start.launcher_button_center, reader.launcher_button_center)

    def test_agent_direct_script_import_does_not_start_agent(self):
        # Use a non-main run name so the real Agent main() cannot run.
        code = (
            "import runpy,sys; sys.path.insert(0,'src'); "
            "ns=runpy.run_path('src/child_session_agent.py', run_name='agent_import_probe'); "
            "import launcher_readonly; "
            "assert ns['_launcher_button_status'] is launcher_readonly.launcher_button_status; "
            "assert ns['LAUNCHER_EXES'] is launcher_readonly.LAUNCHER_EXES; "
            "assert not any(n in sys.modules for n in "
            "('ok','win32gui','comtypes'))"
        )
        subprocess.run([sys.executable, '-B', '-c', code], check=True,
                       cwd=Path(__file__).resolve().parents[1])

    def test_reads_only_direct_child_labels_and_preserves_read_order(self):
        items = [SimpleNamespace(CurrentName='  first  '),
                 RuntimeError('unreadable child'),
                 SimpleNamespace(CurrentName=None),
                 SimpleNamespace(CurrentName='   '),
                 SimpleNamespace(CurrentName='second')]
        def element(i):
            item = items[i]
            if isinstance(item, Exception):
                raise item
            return item
        children = Mock(Length=len(items))
        children.GetElement.side_effect = element
        rect = SimpleNamespace(left=-5, right=2, top=-6, bottom=1)
        button = Mock(spec=['FindAll', 'CurrentBoundingRectangle'])
        button.FindAll.return_value = children
        button.CurrentBoundingRectangle = rect
        uia = Mock(spec=['CreateTrueCondition'])
        api = SimpleNamespace(TreeScope_Children=4)
        status, result = reader.launcher_button_status(button, uia, api)
        self.assertEqual(status, 'first second')
        self.assertIs(result, rect)
        button.FindAll.assert_called_once_with(4, uia.CreateTrueCondition.return_value)
        self.assertEqual(reader.launcher_button_center(rect), (-2, -3))

    def test_empty_and_unreadable_tree_behavior_is_unchanged(self):
        uia = Mock(spec=['CreateTrueCondition'])
        api = SimpleNamespace(TreeScope_Children=4)
        rect = SimpleNamespace(left=2, right=11, top=2, bottom=9)
        button = SimpleNamespace(FindAll=Mock(return_value=SimpleNamespace(Length=0)),
                                 CurrentBoundingRectangle=rect)
        self.assertEqual(reader.launcher_button_status(button, uia, api), ('', rect))
        button.FindAll.side_effect = RuntimeError('tree unavailable')
        with self.assertRaisesRegex(RuntimeError, 'tree unavailable'):
            reader.launcher_button_status(button, uia, api)
