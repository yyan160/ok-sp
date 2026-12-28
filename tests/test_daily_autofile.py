"""一键日常未确认记录的自动留档与交接。全部使用临时目录。"""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from src.daily_flow.actions import ActionGateway, WindowLeaseManager
from src.daily_flow.contracts import ActionPlan, ModuleResult, ModuleStatus
from src.daily_flow.journal import ARCHIVE_DIR_NAME, ActionJournal, PendingOperationError, file_for_return
from src.daily_flow.modules import gift
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.window_retry import INTERRUPTIONS, hard_stop
from tests.test_daily_flow import FakeModule
from tests.test_daily_flow_estate import load_task


class ContinueTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(INTERRUPTIONS.clear)
        self.path = Path(tmp.name)
        self.root = ActionJournal(self.path/'daily-pending.json', self.path/'estate-pending.txt')
        self.root.auto_file = True
        self.plan = ActionPlan('gift', 'gift_give', 'gift', 'gift_submit', '今日可赠送 12 → 9', mutating=True)
        self.task, _ = load_task()
        self.task.config.update({'自动执行授权': True, gift.ENABLED: True})
        self.task.executor.interaction = Mock()
        self.task.executor.interaction.foreground_input.return_value.hwnd_window.visible_monitors = []
        self.next = FakeModule('roam', '下一项', 50)
        self.gateway = ActionGateway(self.task, self.root)

    def play(self, first):
        return DailyOrchestrator(self.task, [first, self.next], self.gateway,
                                 lease_manager=WindowLeaseManager()).run()

    def archives(self):
        folder = self.path / ARCHIVE_DIR_NAME
        files = []
        for result in folder.glob('*.result.json'):
            meta = json.loads(result.read_text(encoding='utf-8'))
            if meta['status'] == '已归档，结果未核对':
                files.append(folder / meta['archived_file'])
                self.assertIn('不计入到账', meta['note'])
                self.assertIn('未确认游戏到账', meta['basis'])
        return files

    def test_gift_count_mismatch_returns_and_continues_once(self):
        def submit(run):
            journal = run.gateway.journal
            journal.mark_uncertain(journal.begin(self.plan), '送礼未核验')
            raise RuntimeError('剩余次数变化不符')
        with patch.object(gift.GiftRun, 'run', autospec=True, side_effect=submit) as send,              patch.object(gift.GiftRun, 'wait', side_effect=['gift', gift.HOME]),              patch.object(gift.GiftRun, 'back') as back, patch.object(self.task, 'sleep'):
            report = self.play(gift.GiftModule())
        self.assertEqual((send.call_count, back.call_count, self.next.calls), (1, 1, 1))
        self.assertEqual(report.modules[0].status, ModuleStatus.PARTIAL)
        self.assertEqual(report.verified_count, 0)
        self.assertFalse(report.pending or self.root.scoped_records())
        self.assertEqual(len(self.archives()), 1)

    def test_old_record_preserved_without_lock(self):
        old = self.root.for_module('gift')
        old.begin(self.plan)
        data = old.path.read_bytes()
        first = FakeModule('gift', '送礼', 10)
        report = self.play(first)
        self.assertFalse(report.pending)
        self.assertEqual((first.calls, self.next.calls), (1, 1))
        self.assertEqual(self.archives()[0].read_bytes(), data)

    def test_estate_error_recovers_without_retry(self):
        def claim(task, lease, gateway):
            gateway.journal.begin_estate('当前可领取')
            return ModuleResult('estate', ModuleStatus.UNCERTAIN, '城市地产',
                                actions=1, returned_home=True)
        first = FakeModule('estate', '城市地产', 10)
        first.run = Mock(side_effect=claim)
        self.task.recover_daily = Mock(return_value='home')
        report = self.play(first)
        self.assertEqual((first.run.call_count, self.next.calls), (1, 1))
        self.assertFalse(report.pending or self.root.scoped_records())

    def test_hard_stop_prevents_navigation(self):
        def submit(run):
            run.gateway.journal.begin(self.plan)
            raise hard_stop('按下 F10')
        with patch.object(gift.GiftRun, 'run', submit), patch.object(gift.GiftRun, 'back') as back:
            self.play(gift.GiftModule())
        self.assertFalse(back.called or self.next.calls)
        self.assertIn('gift', self.root.scoped_records())
        self.assertFalse(self.archives())  # F10 后既不导航，也不解除原提交保护。

    def test_unknown_page_never_blindly_returns(self):
        def submit(run):
            run.gateway.journal.begin(self.plan)
            raise RuntimeError('剩余次数变化不符')
        self.task.recover_daily = Mock(return_value=None)
        with patch.object(gift.GiftRun, 'run', submit), patch.object(gift.GiftRun, 'wait', return_value=None),              patch.object(gift.GiftRun, 'back') as back:
            self.play(gift.GiftModule())
        self.assertFalse(back.called or self.next.calls)
        self.assertIn('gift', self.root.scoped_records())
        self.assertFalse(self.archives())

    def test_unverified_claim_is_not_repeated_by_same_round_final_claim(self):
        # 先模拟行令提交结果不明、归档后返回；追加玩法结束后，原入口补领不可重发该模块。
        self.task.config.update({'侦探行令': True, '城中漫游/足迹': True})
        first = FakeModule('detective', '侦探行令', 10)
        plan = ActionPlan('detective', 'detective-3', 'pass_tasks', 'pass_tasks_claim',
                          '同一行令领取未确认', mutating=True)
        attempts = []

        def claim(task, lease, gateway, **options):
            attempts.append(plan.target_key)
            journal = gateway.journal
            journal.mark_uncertain(journal.begin(plan), '回执未确认')
            return ModuleResult('detective', ModuleStatus.UNCERTAIN, '侦探行令',
                                actions=1, returned_home=True)

        first.run = Mock(side_effect=claim)
        report = self.play(first)
        self.assertEqual(attempts, [plan.target_key])
        self.assertEqual(report.modules[0].status, ModuleStatus.PARTIAL)
        self.assertFalse(report.pending or self.root.scoped_records())
        self.assertEqual(self.next.calls, 1)
        archived = self.archives()
        self.assertEqual(len(archived), 1)
        original = archived[0].read_bytes()

        def new_journal():
            return ActionJournal(self.root.path, self.root.legacy_path)

        with patch.object(self.task, 'build_modules', return_value=[first, self.next]), patch.dict(
            self.task.claim_again.__func__.__globals__, {'ActionJournal': new_journal}
        ):
            self.task.claim_again(self.task.config, report)
        self.assertEqual(attempts, [plan.target_key])
        self.assertEqual(self.next.calls, 2)  # 无关的足迹仍可按正常补领路径运行。
        self.assertEqual(archived[0].read_bytes(), original)
        self.assertFalse(report.pending)
        self.assertEqual(report.unconfirmed_modules, ['detective'])
        report.finish('completed')
        self.assertTrue(report.reconcile_completion())
        self.assertEqual(report.overall_status, 'partial')

        # 下一轮新画面通过核验时，仍能执行不同的真实目标，不永久封锁该模块。
        new_plan = ActionPlan('detective', 'detective-4', 'pass_track', 'pass_track_claim',
                              '新画面已确认新的可领取目标', mutating=True)

        def new_claim(task, lease, gateway, **options):
            attempts.append(new_plan.target_key)
            token = gateway.journal.begin(new_plan)
            gateway.journal.confirm(token, '替身确认新的回执')
            return ModuleResult('detective', ModuleStatus.COMPLETED, '侦探行令',
                                actions=1, verified_actions=1, returned_home=True)

        first.run = Mock(side_effect=new_claim)
        new_report = self.play(first)
        self.assertEqual(attempts, [plan.target_key, new_plan.target_key])
        self.assertFalse(new_report.unconfirmed_modules)
        self.assertEqual(archived[0].read_bytes(), original)

    def test_old_purchase_and_paid_resource_keep_the_existing_locks(self):
        for kind, plan in (
            ('gift', ActionPlan('gift', 'gift_buy', 'gift_shop', 'gift_shop_confirm', '古董币未核对', mutating=True)),
            ('training', ActionPlan('training', 'training_reward', 'single', 'training_confirm', '精力未核对', mutating=True)),
        ):
            with self.subTest(kind=kind):
                old = self.root.for_module(kind)
                old.begin(plan)
                original = old.path.read_bytes()
                first = FakeModule(kind, '待核验付费项', 10)
                report = self.play(first)
                self.assertEqual(first.calls, 0)
                self.assertTrue(report.pending)
                self.assertEqual(old.path.read_bytes(), original)
                self.assertFalse(self.archives())
                old.path.unlink()  # 仅清理本测试自己的临时文件，下一种资源单独检查。

    def test_hotel_refresh_keeps_current_and_previous_local_debit_locks(self):
        # #352 的付费刷新只约束本局，不能被日常留档解锁，也不阻断无关分项。
        scope = self.root.for_module('hotel_refresh')
        plan = ActionPlan('hotel_refresh', 'refresh', '催化剂选择', '刷新',
                          '招待券 200 → 180，刷新次数 3 → 2，原牌组回执不明', mutating=True)
        token = scope.begin(plan)
        scope.mark_uncertain(token, '未核验牌组与扣费')
        original = scope.path.read_bytes()
        record = self.root.scoped_records()['hotel_refresh']
        self.assertTrue(record.archivable)
        self.assertNotIn('hotel_refresh', self.root.orchestration_locks())
        with WindowLeaseManager().acquire() as lease:
            self.assertFalse(scope.file_unverified(lease))
            self.assertFalse(file_for_return(ActionGateway(self.task, scope), lease))
            reopened = self.root.for_module('hotel_refresh')
            self.assertFalse(reopened.file_unverified(lease, record))
        with self.assertRaises(PendingOperationError):
            self.root.for_module('hotel_refresh').assert_clear()
        first = FakeModule('gift', '送礼', 10)
        report = self.play(first)
        self.assertEqual((first.calls, self.next.calls), (1, 1))
        self.assertFalse(report.pending)
        self.assertFalse(self.archives())
        self.assertEqual(scope.path.read_bytes(), original)

    def test_existing_dedicated_review_takes_precedence(self):
        self.task.config['侦探行令'] = True
        old = self.root.for_module('detective')
        old.begin(ActionPlan('detective', 'detective-3', 'pass_tasks', 'pass_tasks_claim',
                             '旧账号或游戏日未核对', mutating=True))
        original = old.path.read_bytes()
        first = FakeModule('detective', '侦探行令', 10)
        first.check_pending = Mock(return_value=False)
        report = self.play(first)
        first.check_pending.assert_called_once()
        self.assertEqual(first.calls, 0)
        self.assertEqual(self.next.calls, 1)
        self.assertTrue(report.pending)
        self.assertEqual(old.path.read_bytes(), original)
        self.assertFalse(self.archives())

    def test_stop_during_archive_keeps_original(self):
        scope = self.root.for_module('gift')
        scope.begin(self.plan)
        original = scope.path.read_bytes()

        def interrupt(stage):
            if stage == 'guard_written':
                hard_stop('按下 F10')

        with WindowLeaseManager().acquire() as lease, patch('src.daily_flow.journal._crash_point', side_effect=interrupt):
            self.assertFalse(scope.file_unverified(lease))
        self.assertEqual(scope.path.read_bytes(), original)
        self.assertFalse(self.archives())

    def test_independent_old_mode_and_unknown_global_keep_original(self):
        self.root.auto_file = False
        old = self.root.for_module('gift')
        old.begin(self.plan)
        original = old.path.read_bytes()
        first = FakeModule('gift', '送礼', 10)
        report = self.play(first)
        self.assertTrue(report.pending)
        self.assertEqual(first.calls, 0)
        self.assertEqual(old.path.read_bytes(), original)
        self.assertFalse(self.archives())

        self.root.auto_file = True
        self.root.path.write_bytes(b'invalid global pending')
        with WindowLeaseManager().acquire() as lease:
            self.assertFalse(self.root.for_module('gift').file_unverified(lease, self.root.scoped_records()['gift']))
        self.assertEqual(old.path.read_bytes(), original)
        self.assertEqual(self.root.path.read_bytes(), b'invalid global pending')
        self.assertFalse(self.archives())
