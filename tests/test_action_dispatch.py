"""ActionGateway.dispatch 在驱动之前失败时的待核记录处理（#27）。

只用临时目录、模拟时钟和记录调用次数的驱动，不碰真实待核文件。
"""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.daily_flow.actions import ActionGateway, WindowLeaseManager
from src.daily_flow.contracts import ActionPlan
from src.daily_flow.journal import ActionJournal, PendingOperationError


class Cancelled(Exception):
    """模拟 OK 框架在任务停止或禁用时抛出的异常。"""


class CountingDriver:
    def __init__(self, journal=None, fail=False):
        self.pending = None
        self.calls = []
        self.fail = fail
        self.journal = journal
        self.pending_at_send = []

    def send(self, action, boxes):
        self.calls.append((action, tuple(boxes)))
        if self.journal is not None:
            self.pending_at_send.append(self.journal.has_pending())
        if self.fail:
            raise OSError('send failed')


class CancellableTask:
    def __init__(self):
        self.cancelled = False
        self.runtime_checks = 0
        self.cancel_at_check = None

    def check_runtime(self):
        self.runtime_checks += 1
        if self.cancelled or self.runtime_checks == self.cancel_at_check:
            raise Cancelled('任务已停止')


class HookJournal(ActionJournal):
    """真实 ActionJournal；只在 begin/reserve 写完记录后插入一个钩子，并禁止确认接口。"""

    after_begin = None
    after_reserve = None

    def begin(self, plan):
        token = super().begin(plan)
        if self.after_begin is not None:
            self.after_begin(token)
        return token

    def reserve_overlay_close(self, token, module_id):
        super().reserve_overlay_close(token, module_id)
        if self.after_reserve is not None:
            self.after_reserve(token)

    def confirm(self, token, evidence=''):
        raise AssertionError('派发失败不得调用表示到账的确认接口')


class DispatchCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.journal = HookJournal(self.dir / 'daily-pending.json', self.dir / 'estate-pending.txt')
        self.task = CancellableTask()
        self.clock = [0.0]
        self.gateway = ActionGateway(self.task, self.journal)
        self.gateway.clock = lambda: self.clock[0]
        self.manager = WindowLeaseManager()
        self.lease = self.manager.acquire()
        self.addCleanup(self.lease.release)
        self.plan = ActionPlan('m', 'claim', 'HOME', 'CLAIM', '领取奖励', timeout=1.0, mutating=True)
        self.view = SimpleNamespace(page='HOME')
        self.driver = CountingDriver(self.journal)

    def dispatch(self, plan=None, lease=None, **kwargs):
        return self.gateway.dispatch(
            plan or self.plan, lease or self.lease, driver=self.driver,
            observe_fresh=lambda: (self.view, ('box',)), target_ok=lambda *_: True, **kwargs)

    def read_record(self):
        return json.loads(self.journal.path.read_text(encoding='utf8'))


class DispatchPendingTests(DispatchCase):
    # ---- 旧代码会留下记录的失败用例 ----

    def test_timeout_after_begin_withdraws_own_record(self):
        tokens = []

        def late(token):
            tokens.append(token)
            self.assertTrue(self.journal.has_pending())
            self.clock[0] = 2.0

        self.journal.after_begin = late
        with self.assertRaisesRegex(RuntimeError, '动作超时，禁止新的输入。'):
            self.dispatch()
        self.assertEqual(len(tokens), 1)
        self.assertEqual(self.driver.calls, [])
        self.assertFalse(self.journal.has_pending())

        # 下一次日常不被本次未发出的记录阻塞。
        self.journal.after_begin = None
        self.clock[0] = 10.0
        receipt = self.dispatch()
        self.assertTrue(receipt.dispatched)
        self.assertEqual(len(self.driver.calls), 1)
        self.assertTrue(self.journal.has_pending())

    def test_lease_invalidated_after_begin_withdraws_own_record(self):
        self.journal.after_begin = lambda token: self.lease.release()
        with self.assertRaisesRegex(RuntimeError, '租约已失效'):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertFalse(self.journal.has_pending())

    def test_task_cancelled_after_begin_withdraws_own_record(self):
        def cancel(token):
            self.task.cancelled = True

        self.journal.after_begin = cancel
        with self.assertRaises(Cancelled):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertFalse(self.journal.has_pending())

    # ---- 对照：必须保留记录或行为不变 ----

    def test_normal_send_keeps_record_written_before_driver(self):
        receipt = self.dispatch()
        self.assertTrue(receipt.dispatched)
        self.assertEqual(self.driver.calls, [('CLAIM', ('box',))])
        self.assertEqual(self.driver.pending_at_send, [True])
        self.assertEqual(self.read_record()['token'], receipt.token)
        self.assertEqual(self.read_record()['uncertain'], '')

    def test_driver_error_marks_uncertain_and_blocks_resend(self):
        self.driver.fail = True
        with self.assertRaises(OSError):
            self.dispatch()
        self.assertEqual(len(self.driver.calls), 1)
        self.assertEqual(self.driver.pending_at_send, [True])
        self.assertIn('OSError', self.read_record()['uncertain'])

        self.driver.fail = False
        with self.assertRaises(PendingOperationError):
            self.dispatch()
        self.assertEqual(len(self.driver.calls), 1)
        self.assertTrue(self.journal.has_pending())

    def test_record_replaced_by_other_token_is_left_untouched(self):
        other = {'token': 'other:x:1', 'module_id': 'other', 'action_id': 'x',
                 'target_key': 'X', 'expected_page': 'HOME', 'expected_effect': '',
                 'created_at': '', 'uncertain': ''}

        def replace(token):
            self.journal.path.write_text(json.dumps(other), encoding='utf8')
            self.clock[0] = 2.0

        self.journal.after_begin = replace
        with self.assertRaisesRegex(RuntimeError, '动作超时'):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertEqual(self.read_record(), other)

    def test_record_marked_uncertain_after_begin_is_kept(self):
        def mark(token):
            self.journal.mark_uncertain(token, '外部标记')
            self.clock[0] = 2.0

        self.journal.after_begin = mark
        with self.assertRaises(RuntimeError):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertEqual(self.read_record()['uncertain'], '外部标记')

    def test_corrupt_record_after_begin_is_kept(self):
        def corrupt(token):
            self.journal.path.write_text('{broken', encoding='utf8')
            self.task.cancelled = True

        self.journal.after_begin = corrupt
        with self.assertRaises(Cancelled):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertEqual(self.journal.path.read_text(encoding='utf8'), '{broken')

    def test_legacy_record_appearing_after_begin_is_never_touched(self):
        def legacy(token):
            self.journal.legacy_path.write_text('old estate', encoding='utf8')
            self.clock[0] = 2.0

        self.journal.after_begin = legacy
        with self.assertRaises(RuntimeError):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertEqual(self.journal.legacy_path.read_text(encoding='utf8'), 'old estate')
        self.assertTrue(self.journal.has_pending())

    def test_existing_pending_blocks_and_is_kept(self):
        self.journal.path.write_text('{"token": "old:y:1", "uncertain": ""}', encoding='utf8')
        before = self.journal.path.read_bytes()
        with self.assertRaises(PendingOperationError):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertEqual(self.journal.path.read_bytes(), before)

    def test_driver_managed_pending_failure_writes_nothing(self):
        # check_runtime 第 4 次调用位于原 begin 之后、驱动之前。
        self.task.cancel_at_check = 4
        with self.assertRaises(Cancelled):
            self.dispatch(driver_managed_pending=True)
        self.assertEqual(self.driver.calls, [])
        self.assertFalse(self.journal.has_pending())

        self.task.cancel_at_check = None
        self.task.runtime_checks = 0
        receipt = self.dispatch(driver_managed_pending=True)
        self.assertIsNone(receipt.token)
        self.assertEqual(len(self.driver.calls), 1)
        self.assertFalse(self.journal.has_pending())

    def _claim_record(self):
        claim = ActionPlan('signin', 'claim', 'HOME', 'signin_claim', '签到', mutating=True)
        return self.journal.begin(claim)

    def _overlay_plan(self):
        return ActionPlan('signin', 'close', 'reward_overlay', 'reward_close_overlay', '关闭弹层', timeout=1.0)

    def test_overlay_continuation_failure_keeps_original_record(self):
        token = self._claim_record()
        self.view = SimpleNamespace(page='reward_overlay')

        def late(_token):
            self.clock[0] = 2.0

        self.journal.after_reserve = late
        with self.assertRaisesRegex(RuntimeError, '动作超时'):
            self.dispatch(self._overlay_plan(), continuation_token=token)
        self.assertEqual(self.driver.calls, [])
        record = self.read_record()
        self.assertEqual(record['token'], token)
        self.assertTrue(record['overlay_close_attempted'])

    def test_overlay_continuation_send_keeps_original_record(self):
        token = self._claim_record()
        self.view = SimpleNamespace(page='reward_overlay')
        receipt = self.dispatch(self._overlay_plan(), continuation_token=token)
        self.assertTrue(receipt.dispatched)
        self.assertIsNone(receipt.token)
        self.assertEqual(len(self.driver.calls), 1)
        self.assertEqual(self.read_record()['token'], token)


class WithdrawWarningTests(DispatchCase):
    """撤销失败或被拒绝时：原异常透传、记录保留、只写脱敏警告（维护者在 #30 的要求）。"""

    def late(self, token):
        self.tokens.append(token)
        self.clock[0] = 2.0

    def setUp(self):
        super().setUp()
        self.tokens = []
        self.journal.after_begin = self.late

    def assert_sanitized(self, message):
        self.assertNotIn(self.tokens[0], message)
        self.assertNotIn(str(self.dir), message)
        self.assertNotIn('CLAIM', message)
        self.assertNotIn('领取奖励', message)

    def test_storage_error_keeps_original_exception_record_and_warns(self):
        with patch.object(HookJournal, 'withdraw_unsent', side_effect=PermissionError(13, '拒绝访问', str(self.dir))), \
                self.assertLogs('src.daily_flow.actions', 'WARNING') as logs, \
                self.assertRaisesRegex(RuntimeError, '动作超时，禁止新的输入。'):
            self.dispatch()
        self.assertEqual(self.driver.calls, [])
        self.assertTrue(self.journal.has_pending())
        self.assertEqual(len(logs.output), 1)
        self.assertIn('存储异常（PermissionError）', logs.output[0])
        self.assert_sanitized(logs.output[0])

    def test_replaced_record_warns_validation_mismatch(self):
        other = {'token': 'other:x:1', 'module_id': 'other', 'action_id': 'x', 'target_key': 'X',
                 'expected_page': 'HOME', 'expected_effect': '', 'created_at': '', 'uncertain': ''}

        def replace(token):
            self.late(token)
            self.journal.path.write_text(json.dumps(other), encoding='utf8')

        self.journal.after_begin = replace
        with self.assertLogs('src.daily_flow.actions', 'WARNING') as logs, \
                self.assertRaisesRegex(RuntimeError, '动作超时'):
            self.dispatch()
        self.assertEqual(self.read_record(), other)
        self.assertIn('校验不符', logs.output[0])
        self.assert_sanitized(logs.output[0])

    def test_incomplete_record_is_kept(self):
        def strip(token):
            self.late(token)
            record = self.read_record()
            del record['expected_effect']
            self.journal.path.write_text(json.dumps(record), encoding='utf8')

        self.journal.after_begin = strip
        with self.assertLogs('src.daily_flow.actions', 'WARNING') as logs, self.assertRaises(RuntimeError):
            self.dispatch()
        self.assertTrue(self.journal.has_pending())
        self.assertNotIn('expected_effect', self.read_record())
        self.assertIn('校验不符', logs.output[0])

    def test_task_logger_is_used_and_its_failure_cannot_replace_the_exception(self):
        seen = []
        self.task.log_warning = lambda text, screenshot=True: seen.append((text, screenshot))
        with patch.object(HookJournal, 'withdraw_unsent', return_value=False), self.assertRaises(RuntimeError):
            self.dispatch()
        self.assertEqual(len(seen), 1)
        self.assertFalse(seen[0][1])
        self.assertIn('校验不符', seen[0][0])

        def broken(*args, **kwargs):
            raise OSError('日志写入失败')
        self.task.log_warning = broken
        self.clock[0] = 0.0
        self.journal.path.unlink()
        with patch.object(HookJournal, 'withdraw_unsent', side_effect=OSError('磁盘')), \
                self.assertRaisesRegex(RuntimeError, '动作超时，禁止新的输入。'):
            self.dispatch()
        self.assertTrue(self.journal.has_pending())

    def test_successful_withdraw_writes_no_warning(self):
        with self.assertNoLogs('src.daily_flow.actions', 'WARNING'), self.assertRaises(RuntimeError):
            self.dispatch()
        self.assertFalse(self.journal.has_pending())


class WithdrawUnsentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.journal = ActionJournal(self.dir / 'daily-pending.json', self.dir / 'estate-pending.txt')
        self.plan = ActionPlan('m', 'claim', 'HOME', 'CLAIM', '领取奖励', mutating=True)

    def test_removes_only_fresh_record_with_same_token(self):
        token = self.journal.begin(self.plan)
        self.assertFalse(self.journal.withdraw_unsent('m:claim:0'))
        self.assertFalse(self.journal.withdraw_unsent(''))
        self.assertTrue(self.journal.has_pending())
        self.assertTrue(self.journal.withdraw_unsent(token))
        self.assertFalse(self.journal.has_pending())
        self.assertFalse(self.journal.withdraw_unsent(token))

    def test_keeps_uncertain_overlay_and_corrupt_records(self):
        token = self.journal.begin(self.plan)
        self.journal.mark_uncertain(token, '发送异常：OSError')
        self.assertFalse(self.journal.withdraw_unsent(token))
        self.assertTrue(self.journal.path.exists())

        self.journal.path.unlink()
        claim = ActionPlan('signin', 'claim', 'HOME', 'signin_claim', '签到', mutating=True)
        token = self.journal.begin(claim)
        self.journal.reserve_overlay_close(token, 'signin')
        self.assertFalse(self.journal.withdraw_unsent(token))
        self.assertTrue(self.journal.path.exists())

        self.journal.path.write_text('{broken', encoding='utf8')
        self.assertFalse(self.journal.withdraw_unsent(token))
        self.assertEqual(self.journal.path.read_text(encoding='utf8'), '{broken')

    def test_incomplete_or_extra_fields_are_kept(self):
        token = self.journal.begin(self.plan)
        record = json.loads(self.journal.path.read_text(encoding='utf8'))
        for changed in ({k: v for k, v in record.items() if k != 'created_at'},
                        {**record, 'updated_at': 'x'}):
            with self.subTest(keys=sorted(changed)):
                self.journal.path.write_text(json.dumps(changed), encoding='utf8')
                self.assertFalse(self.journal.withdraw_unsent(token))
                self.assertEqual(json.loads(self.journal.path.read_text(encoding='utf8')), changed)

    def test_storage_errors_raise_and_keep_the_record(self):
        token = self.journal.begin(self.plan)
        for method in ('read_text', 'unlink'):
            with self.subTest(method=method), \
                    patch.object(type(self.journal.path), method, side_effect=PermissionError(13, '拒绝访问')):
                with self.assertRaises(OSError):
                    self.journal.withdraw_unsent(token)
            self.assertTrue(self.journal.path.exists())
        self.assertTrue(self.journal.withdraw_unsent(token))

    def test_never_touches_legacy_estate_record(self):
        token = self.journal.begin(self.plan)
        self.journal.legacy_path.write_text('old estate', encoding='utf8')
        self.assertTrue(self.journal.withdraw_unsent(token))
        self.assertEqual(self.journal.legacy_path.read_text(encoding='utf8'), 'old estate')
        self.assertTrue(self.journal.has_pending())


if __name__ == '__main__':
    unittest.main()
