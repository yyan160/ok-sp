"""Exercise the real CombatTask entry against a minimal OK framework double."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


class TaskDisabledException(Exception):
    pass


class FakeBaseTask:
    def __init__(self):
        self.default_config = {}
        self.config_type = {}
        self.config = {}
        self.executor = SimpleNamespace(exit_after_task=False, interaction=Mock())
        self.exit_after_task = False
        self.log_warning = Mock()
        self.info_set = Mock()


def load_entry():
    source = Path(__file__).resolve().parents[1] / 'src' / 'tasks' / 'CombatTask.py'
    spec = importlib.util.spec_from_file_location('battle_entry_under_test', source)
    module = importlib.util.module_from_spec(spec)
    doubles = {
        'ok': SimpleNamespace(BaseTask=FakeBaseTask),
        'ok.ui.qt.kit': SimpleNamespace(icon=lambda name: name),
        'ok.task.exceptions': SimpleNamespace(TaskDisabledException=TaskDisabledException),
    }
    # patch.dict 结束时会移走这期间新导入的模块，而 numpy 不能在同一进程里再加载一次，所以先导入好。
    import src.daily_flow.modules.combat  # noqa: F401
    with patch.dict('sys.modules', doubles) as modules:
        modules.pop('src.tasks.BaseSPTask', None)
        spec.loader.exec_module(module)
    return module


class CombatEntryTests(unittest.TestCase):
    def test_main_page_reads_one_frame_and_rejects_overlays(self):
        from src.daily_flow.modules import pc_ui
        from src.daily_flow.modules.reward_ui import HOME, MENU, OVERLAY, Snapshot

        task = load_entry().CombatTask()
        task.executor = SimpleNamespace(feature_set=object())
        frame = object()
        with patch.object(pc_ui, 'read_pc', return_value=Snapshot(MENU)) as read:
            self.assertEqual(task.main_page(frame, 'detective'), MENU)
            read.assert_called_once_with(frame, task, task.executor.feature_set, 'detective')
            task.frame = object()
            self.assertTrue(task.in_menu())
            read.assert_called_with(task.frame, task, task.executor.feature_set, 'roam')
            read.return_value = Snapshot(HOME)
            self.assertTrue(task.in_world(frame))
            read.assert_called_with(frame, task, task.executor.feature_set, 'roam')
            task.frame = None
            self.assertFalse(task.in_world())
            for view in (Snapshot(OVERLAY), Snapshot()):
                read.return_value = view
                self.assertIsNone(task.main_page(frame))

    def test_simple_attack_default_and_exit_modes_refused_before_lease(self):
        from src.daily_flow.modules.combat import ATTACK, LOCK_ONCE, OPTIONAL, SINGLE
        module = load_entry()
        for source in ('native', 'task', 'config'):
            with self.subTest(source=source):
                task = module.CombatTask()
                # #142：普攻、格挡、闪避默认开启；开场锁敌、无计时战斗和 Q/E 默认关闭。
                for key in (ATTACK, *OPTIONAL.values()):
                    self.assertIs(task.default_config[key], True)
                for key in (LOCK_ONCE, SINGLE, '大招 Q', '技能 E'):
                    self.assertIs(task.default_config[key], False)
                if source == 'native':
                    task.executor.exit_after_task = True
                elif source == 'task':
                    task.exit_after_task = True
                else:
                    task.config['Exit After Task'] = True
                with patch.object(module, 'acquire_window_lease') as acquire:
                    with self.assertRaises(TaskDisabledException):
                        task.run()
                acquire.assert_not_called()
                task.executor.interaction.foreground_input.assert_not_called()

    def test_exit_toggle_cannot_report_success_and_monitor_is_detached(self):
        module = load_entry()
        task = module.CombatTask()
        native = SimpleNamespace(hwnd_window=SimpleNamespace(visible_monitors=[]))
        native.hwnd_window.visible_monitors.append(native)
        task.executor.interaction.foreground_input.return_value = native

        def run(task, driver, lease, journal):
            task.executor.exit_after_task = True
            return '模拟结束'

        lease = Mock()
        lease.__enter__ = Mock(return_value=lease)
        lease.__exit__ = Mock(return_value=False)
        with (patch.object(module, 'acquire_window_lease', return_value=lease),
              patch.object(module.battle_mode, 'ensure_simple'),
              patch.object(module, 'ActionJournal', return_value=SimpleNamespace(assert_clear=Mock())), patch.object(module, 'run_combat', autospec=True, side_effect=run),
              self.assertRaises(TaskDisabledException)):
            task.run()
        self.assertEqual([], native.hwnd_window.visible_monitors)
        task.info_set.assert_not_called()


if __name__ == '__main__':
    unittest.main()
