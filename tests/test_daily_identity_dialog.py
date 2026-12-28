"""#376 一键日常入口与账号核对窗口。只用替身执行器、临时账本和模拟账号。"""
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import MagicMock, Mock, patch

from src import daily_resume_dialog as ui
from src.daily_flow.checkpoint_identity import CheckpointIdentity
from src.daily_flow.contracts import EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.daily_resume import CheckpointStore
from src.daily_flow.window_lease import acquire_window_lease, default_lease_manager
from src.daily_flow.window_retry import INTERRUPTIONS


class FirstItem:
    module_id = 'mail'
    title = config_key = '邮件'
    order = 1
    evidence_level = EvidenceLevel.LIVE_VERIFIED

    def run(self, task, lease, gateway, **kwargs):
        lease.assert_valid()
        return ModuleResult('mail', ModuleStatus.COMPLETED, self.title, self.evidence_level,
                            actions=1, verified_actions=1, returned_home=True)


@unittest.skipUnless(find_spec('ok') and find_spec('PySide6'), '需要 OK 与 Qt')
class IdentityDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from PySide6.QtWidgets import QWidget
        from ok import og
        from ok.util.config import Config
        from src.tasks import DailyUnifiedTask as entry

        INTERRUPTIONS.clear()
        self.addCleanup(INTERRUPTIONS.clear)
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(Config, 'config_folder', str(self.tmp)))
        self.enterContext(patch.object(og, 'app', NS(tr=lambda text: text), create=True))
        self.enterContext(patch.object(og, 'my_app', MagicMock(), create=True))
        self.executor = MagicMock(exit_event=Mock(is_set=lambda: False), exit_after_task=False)
        self.task = entry.DailyUnifiedTask(executor=self.executor, app=None)
        self.task.load_config()
        self.task.config.update({'邮件': True, '城市地产': False, '保存执行报告': False,
                                 '自动执行授权': True, '跨任务共享预算': False})
        self.store = CheckpointStore(ui.checkpoint_path_for(self.task))
        self.assertEqual(self.store.path.parent.resolve(), self.tmp.resolve())
        self.enterContext(patch.object(entry, 'ActionJournal', lambda: ui.journal_for(self.store.path)))
        self.enterContext(patch.object(self.task, 'build_modules', return_value=[FirstItem()]))
        self.enterContext(patch('src.daily_preset_dialog.busy', return_value=False))
        self.identity = CheckpointIdentity('cn:2026-12-25', 'a' * 32)
        self.win = QWidget()
        self.win.resize(900, 640)
        self.addCleanup(self.win.deleteLater)
        self.desk = MagicMock(task=self.task)
        self.desk.window.return_value = self.win

    def run_daily(self):
        def observe(task, path, create):
            self.assertTrue(default_lease_manager().held)
            self.assertTrue(create)
            self.assertEqual(self.store.path, path)
            return self.identity

        with patch('src.daily_checkpoint_context.read_bound_identity', side_effect=observe) as read:
            self.task.run()
            read.assert_called_once()
        cp = self.store.load()
        self.assertEqual(cp.account_digest, self.identity.account_digest)
        self.assertEqual(cp.cycle_key, self.identity.cycle_key)
        self.assertEqual(next(i.state for i in cp.items if i.module_id == 'mail'), 'done')
        return self.store.path.read_bytes()

    def test_busy_or_unauthorized_never_read_or_replace_identity(self):
        original = self.run_daily()
        with patch('src.daily_checkpoint_context.read_bound_identity') as read:
            with acquire_window_lease():
                self.task.run()
            self.task.config['自动执行授权'] = False
            self.task.run()
            read.assert_not_called()
        self.assertEqual(self.store.path.read_bytes(), original)

    def test_explicit_check_observes_once_and_never_runs_tasks_or_clears_progress(self):
        from ok.ui.qt.kit import Dialog
        original = self.run_daily()
        for evidence, code in [(self.identity, 'ok'),
                               (CheckpointIdentity(self.identity.cycle_key, 'b' * 32), 'account_changed'),
                               (CheckpointIdentity('cn:2026-12-26', 'a' * 32), 'cycle_changed'),
                               (CheckpointIdentity(), 'cycle_changed')]:
            scheduled = []
            read = Mock(return_value=evidence)

            def inspect(dialog):
                read.assert_not_called()
                dialog.confirm_box.setChecked(True)
                dialog.check_account.click()
                dialog.check_account.click()
                self.assertEqual(len(scheduled), 1)
                self.assertFalse(dialog.ok_button.isEnabled())
                scheduled.pop()()
                dialog._show_check()
                self.assertEqual(dialog.model.reason_code, code)
                self.assertFalse(dialog.model.auto_start)
                self.assertNotIn(self.identity.account_digest, dialog.summary.toPlainText())
                self.assertFalse(dialog.ok_button.isEnabled())
                return False

            with self.subTest(code=code), patch.object(self.task, 'preview_checkpoint_identity', read), \
                    patch('PySide6.QtCore.QThreadPool.globalInstance', return_value=NS(start=scheduled.append)), \
                    patch.object(Dialog, 'exec', inspect):
                model = ui.show_resume_preview(self.desk)
                self.assertEqual(model.reason_code, code)
                read.assert_called_once()
                self.assertEqual(self.store.path.read_bytes(), original)
                self.executor.start.assert_not_called()

    def test_close_cancels_a_queued_check_without_reading_frames(self):
        from ok.ui.qt.kit import Dialog
        original = self.run_daily()
        queued = []

        def close(dialog):
            dialog.check_account.click()
            return False

        with patch('PySide6.QtCore.QThreadPool.globalInstance', return_value=NS(start=queued.append)), \
                patch.object(Dialog, 'exec', close), patch('src.daily_checkpoint_context._binding') as binding:
            ui.show_resume_preview(self.desk)
            self.app.processEvents()
            self.executor.method.capture_hwnd = 1
            queued.pop()()
            binding.assert_not_called()
            self.executor.method.get_frame.assert_not_called()
            self.assertEqual(self.store.path.read_bytes(), original)
