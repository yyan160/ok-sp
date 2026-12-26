"""用临时账本检查任务和人工归档的进程内互斥，不调用游戏或键鼠。"""
import ast
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from src.daily_flow import actions, journal
from src.daily_flow.contracts import ActionPlan
from tests.test_architecture import imports, under


class LeaseBoundaryTests(TestCase):
    def test_existing_imports_share_classes_and_singleton(self):
        from src.daily_flow import window_lease
        for name in ('LeaseBusy', 'WindowLease', 'WindowLeaseManager',
                     'acquire_window_lease', 'default_lease_manager'):
            self.assertIs(getattr(actions, name), getattr(window_lease, name), name)
        self.assertIs(actions.default_lease_manager(), window_lease.default_lease_manager())

    def test_no_reverse_imports_even_inside_archive(self):
        source = Path(__file__).resolve().parents[1] / 'src' / 'daily_flow'
        for filename, forbidden in [('journal.py', 'src.daily_flow.actions'), ('window_lease.py', 'src')]:
            tree = ast.parse((source / filename).read_text(encoding='utf-8-sig'))
            for line, target in imports(tree, 'src.daily_flow'):
                self.assertFalse(under(target, forbidden), f'{filename}:{line} 不应依赖 {target}')


class WindowLeaseTests(TestCase):
    def test_release_on_error_and_stale_owner(self):
        manager = actions.WindowLeaseManager()
        with self.assertRaisesRegex(ValueError, 'interrupted'):
            with actions.acquire_window_lease(manager) as old:
                self.assertTrue(manager.held)
                self.assertFalse(actions.default_lease_manager().held)
                raise ValueError('interrupted')
        self.assertFalse(manager.held)
        with manager.acquire() as current:
            old.release()
            with self.assertRaisesRegex(RuntimeError, '租约已失效'):
                old.assert_valid()
            current.assert_valid()
            with self.assertRaisesRegex(actions.LeaseBusy, '已有任务正在操作游戏窗口'):
                manager.acquire()
        self.assertFalse(manager.held)

    def test_task_and_archive_exclude_each_other_in_both_directions(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        book = journal.ActionJournal(root / 'daily-pending.json', root / 'estate-pending.txt')
        book.begin(ActionPlan('mail', 'mail-1', 'mail', 'mail_all', '邮件已领取', mutating=True))
        record, = journal.list_pending_records(book)
        original = book.path.read_bytes()

        def archive():
            journal.archive_pending_record(record, confirmed=True, journal=book)

        workers = self.enterContext(ThreadPoolExecutor(max_workers=1))
        with actions.acquire_window_lease():
            with self.assertRaisesRegex(journal.PendingArchiveError, '有任务正在操作') as caught:
                workers.submit(archive).result(timeout=5)
            self.assertIsInstance(caught.exception.__cause__, actions.LeaseBusy)
            self.assertEqual(book.path.read_bytes(), original)

        # 归档已经复核记录、还未移动文件时，另一线程的任务必须立即被拒绝。
        verified, proceed = Event(), Event()

        def pause(step):
            if step == 'verified':
                verified.set()
                if not proceed.wait(5):
                    raise TimeoutError('归档等待测试超时')

        with patch.object(journal, '_crash_point', pause):
            pending = workers.submit(archive)
            try:
                self.assertTrue(verified.wait(5))
                self.assertTrue(actions.default_lease_manager().held)
                with self.assertRaises(actions.LeaseBusy):
                    actions.acquire_window_lease()
            finally:
                proceed.set()
            pending.result(timeout=5)
        self.assertFalse(book.has_pending())
        with actions.acquire_window_lease() as lease:
            lease.assert_valid()
