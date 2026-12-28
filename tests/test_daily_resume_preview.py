"""一键日常与结果页的断点恢复预览测试（Part of #376）。

使用独立临时进度文件模拟中断与重启，不连接游戏、不发送输入、不自动开跑。
"""
import importlib.util
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from src import daily_resume_dialog as rdialog
from src.daily_flow.contracts import ModuleResult, ModuleStatus
from src.daily_flow.daily_checkpoint_runtime import plan_order_and_digest
from src.daily_flow.daily_resume import (
    BudgetSnapshot,
    CheckpointStore,
    compute_config_digest,
    from_daily_report,
)
from src.daily_flow.journal import ActionJournal
from src.daily_flow.report import DailyReport


def _interrupted_checkpoint(order, digest, *, budget=None):
    report = DailyReport.create()
    report.modules = [
        ModuleResult('estate', ModuleStatus.COMPLETED, '城市地产', verified_actions=1, note='已核验'),
        ModuleResult('mail', ModuleStatus.PENDING, '邮件', note='未开始'),
        ModuleResult('training', ModuleStatus.PARTIAL, '自动历练', verified_actions=1, note='已打 1/3 场'),
        ModuleResult('roam', ModuleStatus.PENDING, '城中漫游/足迹', note='未开始'),
    ]
    report.finish('partial')
    return from_daily_report(
        report,
        order,
        cycle_key='2026-12-26',
        account_digest='acct_hash_demo',
        config_digest=digest,
        budget=budget,
        partial_remaining={'training': 2},
        stop_reason='manual_f10',
    )


class ResumePreviewLogicTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.store = CheckpointStore(self.tmp / 'daily-resume.json')
        self.journal = rdialog.journal_for(self.store.path)
        self.order = ('estate', 'mail', 'training', 'roam')
        self.digest = compute_config_digest(self.order)

    def test_restart_lists_only_continuable_items_and_never_auto_starts(self):
        # 1. 模拟中断并持久化临时进度（含已完成、未开始、部分完成），重启后用新 CheckpointStore 读取
        cp = _interrupted_checkpoint(
            self.order,
            self.digest,
            budget=BudgetSnapshot(enabled=True, confirmed=True, energy_used=30, energy_remaining=90, source='shared_budget_374'),
        )
        self.store.save(cp)

        restarted_store = CheckpointStore(self.tmp / 'daily-resume.json')
        model = rdialog.inspect_resume(
            restarted_store,
            current_order=self.order,
            current_config_digest=self.digest,
            current_cycle_key='2026-12-26',
            current_account_digest='acct_hash_demo',
            current_budget=BudgetSnapshot(enabled=True, confirmed=True, energy_used=30, energy_remaining=90, source='shared_budget_374'),
            journal=self.journal,
        )
        self.assertTrue(model.has_checkpoint)
        self.assertTrue(model.can_resume)
        self.assertTrue(model.can_execute_spending)
        self.assertFalse(model.auto_start)
        self.assertTrue(model.requires_explicit_confirm)
        # 已完成的城市地产不在可继续项中；仅列出未开始和部分完成的剩余项
        self.assertEqual(model.done_titles, ('城市地产',))
        self.assertIn('邮件', model.runnable_titles)
        self.assertIn('城中漫游/足迹', model.runnable_titles)
        self.assertTrue(any('自动历练' in t and '2' in t for t in model.runnable_titles))
        self.assertNotIn('城市地产', model.runnable_titles)

    def test_missing_budget_account_cycle_or_pending_evidence_blocks_spending(self):
        cp = _interrupted_checkpoint(self.order, self.digest)
        self.store.save(cp)

        # 1. 缺少实时预算依据 -> 禁止执行消费项（自动历练被拦截），但非消费项仍可列出
        m_no_budget = rdialog.inspect_resume(
            self.store,
            current_order=self.order,
            current_config_digest=self.digest,
            current_cycle_key='2026-12-26',
            current_account_digest='acct_hash_demo',
            current_budget=None,
            journal=self.journal,
        )
        self.assertTrue(m_no_budget.can_resume)
        self.assertFalse(m_no_budget.can_execute_spending)
        self.assertIn('自动历练', m_no_budget.budget_blocked_titles)
        self.assertIn('邮件', m_no_budget.runnable_titles)
        self.assertTrue(any('预算' in s for s in m_no_budget.missing_evidences))

        # 2. 缺少刷新周期依据 -> 不可沿用旧进度且禁止执行消费操作
        m_no_cycle = rdialog.inspect_resume(
            self.store,
            current_order=self.order,
            current_config_digest=self.digest,
            current_cycle_key='',
            current_account_digest='acct_hash_demo',
            current_budget=BudgetSnapshot(enabled=True, confirmed=True, energy_remaining=90, source='shared_budget_374'),
            journal=self.journal,
        )
        self.assertFalse(m_no_cycle.can_resume)
        self.assertEqual(m_no_cycle.reason_code, 'cycle_changed')
        self.assertFalse(m_no_cycle.can_execute_spending)
        self.assertIn('自动历练', m_no_cycle.budget_blocked_titles)

        # 3. 缺少账号依据 -> 不可沿用旧进度且禁止执行消费操作
        m_no_acct = rdialog.inspect_resume(
            self.store,
            current_order=self.order,
            current_config_digest=self.digest,
            current_cycle_key='2026-12-26',
            current_account_digest='',
            current_budget=BudgetSnapshot(enabled=True, confirmed=True, energy_remaining=90, source='shared_budget_374'),
            journal=self.journal,
        )
        self.assertFalse(m_no_acct.can_resume)
        self.assertEqual(m_no_acct.reason_code, 'account_changed')
        self.assertFalse(m_no_acct.can_execute_spending)
        self.assertIn('自动历练', m_no_acct.budget_blocked_titles)

        # 4. 缺少实时待核验记录来源 -> pending_unverified 且禁止执行消费操作
        m_no_journal = rdialog.inspect_resume(
            self.store,
            current_order=self.order,
            current_config_digest=self.digest,
            current_cycle_key='2026-12-26',
            current_account_digest='acct_hash_demo',
            current_budget=BudgetSnapshot(enabled=True, confirmed=True, energy_remaining=90, source='shared_budget_374'),
            journal=None,
            live_pending_records=None,
        )
        self.assertFalse(m_no_journal.can_resume)
        self.assertEqual(m_no_journal.reason_code, 'pending_unverified')
        self.assertFalse(m_no_journal.can_execute_spending)

        # 5. 存在真实待核验记录 -> 保留待核验限制，不可重发，清除断点也不删待核验记录
        pending_file = self.tmp / 'daily-pending.json'
        pending_file.write_text(json.dumps({
            'version': 1, 'module': 'mail', 'operation': 'mail:mail_all',
            'created_at': '2026-12-26T10:00:00+08:00',
        }), encoding='utf-8')
        m_locked = rdialog.inspect_resume(
            self.store,
            current_order=self.order,
            current_config_digest=self.digest,
            current_cycle_key='2026-12-26',
            current_account_digest='acct_hash_demo',
            current_budget=BudgetSnapshot(enabled=True, confirmed=True, energy_remaining=90, source='shared_budget_374'),
            journal=self.journal,
        )
        self.assertFalse(m_locked.can_execute_spending)
        self.assertTrue(m_locked.pending_titles)
        self.assertEqual(m_locked.runnable_titles, ())

        rdialog.clear_checkpoint_only(self.store)
        self.assertFalse(self.store.exists())
        self.assertTrue(pending_file.exists())

    def test_journal_for_isolates_legacy_estate_pending_path_and_preserves_after_clear(self):
        """#418 审查回归：journal_for(checkpoint_path) 须隔离 legacy_path，独立目录旧地产记录可见、清除进度后保留且不跨目录串读。"""
        dir_with_legacy = self.tmp / 'profile_a'
        dir_clean = self.tmp / 'profile_b'
        fake_cwd = self.tmp / 'fake_cwd'
        dir_with_legacy.mkdir()
        dir_clean.mkdir()
        (fake_cwd / 'configs').mkdir(parents=True)

        cp = _interrupted_checkpoint(
            self.order,
            self.digest,
            budget=BudgetSnapshot(enabled=True, confirmed=True, energy_remaining=90, source='shared_budget_374'),
        )
        store_a = CheckpointStore(dir_with_legacy / 'daily-resume.json')
        store_b = CheckpointStore(dir_clean / 'daily-resume.json')
        store_a.save(cp)
        store_b.save(cp)

        # 1. 独立目录 profile_a 放入旧地产待核记录 estate-pending.txt（不放 daily-pending.json）
        legacy_a = dir_with_legacy / 'estate-pending.txt'
        legacy_content = 'estate_income|2026-12-26T10:00:00+08:00|pending\n'
        legacy_a.write_text(legacy_content, encoding='utf-8')
        journal_a = rdialog.journal_for(store_a.path)
        self.assertEqual(journal_a.legacy_path, legacy_a)

        model_a = rdialog.inspect_resume(
            store_a,
            current_order=self.order,
            current_config_digest=self.digest,
            current_cycle_key='2026-12-26',
            current_account_digest='acct_hash_demo',
            current_budget=BudgetSnapshot(enabled=True, confirmed=True, energy_remaining=90, source='shared_budget_374'),
            journal=journal_a,
        )
        self.assertIn('estate-pending.txt', model_a.live_pending_files)
        self.assertFalse(model_a.can_execute_spending)
        self.assertEqual(model_a.pending_titles, ('城市地产',))
        self.assertNotIn('城市地产', model_a.done_titles)
        self.assertNotIn('城市地产', model_a.runnable_titles)

        # 清除旧进度文件后，同目录的旧地产待核记录必须完整保留
        rdialog.clear_checkpoint_only(store_a)
        self.assertFalse(store_a.exists())
        self.assertTrue(legacy_a.exists())
        self.assertEqual(legacy_a.read_text(encoding='utf-8'), legacy_content)

        # 2. 另一干净目录 profile_b，即使当前工作目录下存在默认 configs/estate-pending.txt，也不得串读
        (fake_cwd / 'configs' / 'estate-pending.txt').write_text(legacy_content, encoding='utf-8')
        prev_cwd = os.getcwd()
        os.chdir(fake_cwd)
        try:
            journal_b = rdialog.journal_for(store_b.path)
            self.assertEqual(journal_b.legacy_path, dir_clean / 'estate-pending.txt')
            model_b = rdialog.inspect_resume(
                store_b,
                current_order=self.order,
                current_config_digest=self.digest,
                current_cycle_key='2026-12-26',
                current_account_digest='acct_hash_demo',
                current_budget=BudgetSnapshot(enabled=True, confirmed=True, energy_remaining=90, source='shared_budget_374'),
                journal=journal_b,
            )
            self.assertEqual(model_b.live_pending_files, ())
            self.assertEqual(model_b.pending_titles, ())
            self.assertTrue(model_b.can_resume)
        finally:
            os.chdir(prev_cwd)

    def test_unified_spending_digest_consistency_legacy_checkpoint_and_spending_blocks(self):
        """保存端与预览端共用消费摘要；旧断点可读但不沿用旧授权，缺预算时旅馆与送礼亦拦截。"""
        cfg = {
            '城市地产': True,
            '邮件': True,
            '自动历练': True,
            '允许消耗精力领奖': False,
            '每日送礼': True,
            '礼物不够就去买': False,
            '最多花多少古董币': 0,
            '跨任务共享预算': False,
            '共享精力上限': 0,
            '共享精力预留': 0,
            '共享空闲行程上限': 0,
            '共享空闲行程预留': 0,
            '希尔伯特旅馆': True,
            '咖啡工坊': True,
            '保存执行报告': False,
        }
        extras_cfg = {
            'extra_hotel': {
                '刷取次数': 1, '自动领取宝箱奖励': False, '领奖倍率': '单倍领取',
                '四层速刷': False, '自动点会员特权': True,
            },
            'extra_coffee': {'领取次数': 0},
        }
        rt_order, rt_digest = plan_order_and_digest(cfg, extra_configs=extras_cfg)
        dlg_order, dlg_digest = rdialog.current_order_and_digest(cfg, extra_configs=extras_cfg)
        self.assertEqual((rt_order, rt_digest), (dlg_order, dlg_digest))

        # 已选旅馆仅切换「自动点会员特权」时两端摘要同步变化；未选旅馆时切换该项不影响摘要
        perks_off_extras = {**extras_cfg, 'extra_hotel': {**extras_cfg['extra_hotel'], '自动点会员特权': False}}
        self.assertEqual(
            plan_order_and_digest(cfg, extra_configs=perks_off_extras),
            rdialog.current_order_and_digest(cfg, extra_configs=perks_off_extras),
        )
        self.assertNotEqual(dlg_digest, rdialog.current_order_and_digest(cfg, extra_configs=perks_off_extras)[1])
        cfg_no_hotel = {**cfg, '希尔伯特旅馆': False}
        self.assertEqual(
            rdialog.current_order_and_digest(cfg_no_hotel, extra_configs=extras_cfg),
            rdialog.current_order_and_digest(cfg_no_hotel, extra_configs=perks_off_extras),
        )

        # 1. 旧版未含消费键的断点仍可读出，但在新版含消费键的预览下禁止沿用旧授权
        old_order, old_digest = plan_order_and_digest(cfg, extra_configs=extras_cfg, include_spending_keys=False)
        self.assertNotEqual(old_digest, dlg_digest)
        rep = DailyReport.create()
        rep.modules = [
            ModuleResult('estate', ModuleStatus.COMPLETED, '城市地产', verified_actions=1, note='已完成'),
            ModuleResult('gift', ModuleStatus.PENDING, '每日送礼', note='未开始'),
            ModuleResult('extra_hotel', ModuleStatus.PENDING, '希尔伯特旅馆', note='未开始'),
            ModuleResult('extra_coffee', ModuleStatus.PENDING, '咖啡工坊', note='未开始'),
        ]
        rep.finish('partial')
        legacy_cp = from_daily_report(
            rep, old_order, cycle_key='2026-12-26', account_digest='acct_1',
            config_digest=old_digest, stop_reason='manual_f10',
        )
        self.store.save(legacy_cp)

        verified_budget = BudgetSnapshot(enabled=True, confirmed=True, energy_remaining=90, idle_trip_remaining=40, source='shared_budget_374')
        legacy_model = rdialog.inspect_resume(
            self.store,
            current_order=dlg_order,
            current_config_digest=dlg_digest,
            current_cycle_key='2026-12-26',
            current_account_digest='acct_1',
            current_budget=verified_budget,
            journal=self.journal,
        )
        self.assertTrue(legacy_model.has_checkpoint)
        self.assertEqual(legacy_model.done_titles, ('城市地产',))
        self.assertFalse(legacy_model.can_resume)
        self.assertFalse(legacy_model.can_execute_spending)
        self.assertEqual(legacy_model.reason_code, 'config_changed')
        for spend_title in ('每日送礼', '希尔伯特旅馆', '咖啡工坊'):
            self.assertIn(spend_title, legacy_model.budget_blocked_titles)

        # 2. 新版断点在配置未变但缺少预算依据时，旅馆与送礼均进入消费拦截列表
        new_cp = from_daily_report(
            rep, rt_order, cycle_key='2026-12-26', account_digest='acct_1',
            config_digest=rt_digest, stop_reason='manual_f10',
        )
        self.store.save(new_cp)
        no_budget_model = rdialog.inspect_resume(
            self.store,
            current_order=dlg_order,
            current_config_digest=dlg_digest,
            current_cycle_key='2026-12-26',
            current_account_digest='acct_1',
            current_budget=None,
            journal=self.journal,
        )
        self.assertTrue(no_budget_model.can_resume)
        self.assertFalse(no_budget_model.can_execute_spending)
        for spend_title in ('每日送礼', '希尔伯特旅馆', '咖啡工坊'):
            self.assertIn(spend_title, no_budget_model.budget_blocked_titles)
            self.assertNotIn(spend_title, no_budget_model.runnable_titles)


@unittest.skipUnless(all(importlib.util.find_spec(m) for m in ('ok', 'PySide6')), '需要 OK 和 Qt')
class ResumePreviewOffscreenUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.store = CheckpointStore(self.tmp / 'daily-resume.json')
        self.journal = rdialog.journal_for(self.store.path)

    def test_desk_keeps_375_presets_button_adds_resume_preview_and_blocks_while_busy(self):
        from ok import og
        from ok.core.events import communicate
        from ok.ui.qt.kit import Dialog
        from ok.ui.qt.tasks.tasks_page import TasksPage
        from ok.util.config import Config
        from src import look
        from src.tasks.DailyUnifiedTask import DailyUnifiedTask

        self.enterContext(patch.object(Config, 'config_folder', str(self.tmp)))
        executor = MagicMock(paused=True, current_task=None, exclusive_owner=None, basic_options={})
        task = DailyUnifiedTask(executor=executor, app=None)
        task.load_config()
        task._enabled = False
        executor.onetime_tasks, executor.trigger_tasks, executor.onetime_task_queue = [task], [], []
        executor.active_trigger_task_count.return_value = 0
        device = MagicMock()
        device.get_preferred_device.return_value = dict(device='windows', connected=False, resolution='')
        for key, value in dict(executor=executor, task_manager=None, app=SimpleNamespace(tr=lambda s: s),
                               config={'gui_title': 'ok-sp助手'}, device_manager=device).items():
            self.enterContext(patch.object(og, key, value, create=True))
        self.assertTrue(look.install())
        self.addCleanup(lambda: look._undo and look.uninstall())

        page = TasksPage()
        self.addCleanup(page.deleteLater)
        self.addCleanup(self.assertNotIn, page._on_task_event, communicate.task._subscribers)
        self.addCleanup(page.dispose)
        desk = page.desk
        self.assertIsNotNone(desk)
        # 保留 #375 日常方案按钮，同时新增恢复预览按钮；启动/打开不自动开跑
        self.assertEqual(desk.presets.say.text, '日常方案')
        self.assertEqual(desk.resume_preview.say.text, '恢复预览')
        self.assertFalse(desk.presets.isHidden())
        self.assertFalse(desk.resume_preview.isHidden())
        executor.start.assert_not_called()

        # 写入临时中断断点（含已完成、未开始、部分完成消费项）
        order = ('estate', 'mail', 'training', 'roam')
        digest = compute_config_digest(order)
        cp = _interrupted_checkpoint(order, digest)
        cp_path = rdialog.checkpoint_path_for(task)
        CheckpointStore(cp_path).save(cp)

        # 运行中保护：任务忙碌时拒绝打开恢复预览
        with patch('src.daily_preset_dialog.busy', return_value=True), patch.object(desk, 'hint') as hint_mock:
            rdialog.show_resume_preview(desk)
            hint_mock.assert_called_once()
        self.assertTrue(CheckpointStore(cp_path).exists())

        # 取消/关闭恢复预览不删除断点文件、不启动任务
        def inspect_cancel(dlg):
            self.assertFalse(dlg.ok_button.isEnabled())
            self.assertIn('不自动开跑', dlg.summary.toPlainText())
            return False

        with patch('src.daily_preset_dialog.busy', return_value=False), \
                patch.object(Dialog, 'exec', inspect_cancel):
            rdialog.show_resume_preview(desk)
        self.assertTrue(CheckpointStore(cp_path).exists())

        # 显式勾选确认后仅清除旧进度，不自动开跑；独立目录的旧地产待核记录可见且清除进度后仍保留
        legacy_file = self.tmp / 'estate-pending.txt'
        legacy_file.write_text('estate_income|2026-12-26T10:00:00+08:00|pending\n', encoding='utf-8')

        def confirm_and_accept(dlg):
            self.assertIn('待核验阻断（不可重发）', dlg.summary.toPlainText())
            self.assertIn('estate-pending.txt', dlg.model.live_pending_files)
            dlg.confirm_box.setChecked(True)
            self.assertTrue(dlg.ok_button.isEnabled())
            return dlg.validate()

        with patch('src.daily_preset_dialog.busy', return_value=False), \
                patch.object(Dialog, 'exec', confirm_and_accept):
            rdialog.show_resume_preview(desk)
        self.assertFalse(CheckpointStore(cp_path).exists())
        self.assertTrue(legacy_file.exists())

    def test_overview_result_page_shows_readonly_resume_preview_when_checkpoint_exists(self):
        from src.overview import Overview

        order = ('estate', 'mail', 'training', 'roam')
        digest = compute_config_digest(order)
        self.store.save(_interrupted_checkpoint(order, digest))

        report = DailyReport.create()
        report.modules = [
            ModuleResult('estate', ModuleStatus.COMPLETED, '城市地产', verified_actions=1, note='已核验'),
            ModuleResult('mail', ModuleStatus.PENDING, '邮件', note='未开始'),
        ]
        report.finish('partial')

        view = Overview()
        self.addCleanup(view.deleteLater)
        view.pending_journal = self.journal
        view.resume_store = self.store
        view.show_observation(report.to_observation())
        self.app.processEvents()

        text = view.toPlainText()
        self.assertIn('断点恢复预览（只读 · 不自动开跑）', text)
        self.assertIn('已完成（跳过不重做）：城市地产', text)
        self.assertIn('消费项已拦截（缺预算/依据）：自动历练', text)
        self.assertIn('不会自动开跑', text)

        # 无断点文件时不展示恢复预览块
        empty_store = CheckpointStore(self.tmp / 'missing-resume.json')
        view.resume_store = empty_store
        view.show_observation(report.to_observation())
        self.app.processEvents()
        self.assertNotIn('断点恢复预览（只读 · 不自动开跑）', view.toPlainText())

        # 有断点且有待核验记录：恢复预览展示在待核入口之前，待核入口仅出现一次
        from src.overview import PENDING_ENTRY
        pending_file = self.tmp / 'daily-pending.json'
        pending_file.write_text(json.dumps({
            'version': 1, 'module': 'mail', 'operation': 'mail:mail_all',
            'created_at': '2026-12-26T10:00:00+08:00',
        }), encoding='utf-8')
        view.resume_store = self.store
        view.show_observation(report.to_observation())
        self.app.processEvents()
        locked_text = view.toPlainText()
        self.assertIn('断点恢复预览（只读 · 不自动开跑）', locked_text)
        self.assertIn('待核验阻断（不可重发）', locked_text)
        self.assertEqual(locked_text.count(PENDING_ENTRY), 1)
        self.assertLess(locked_text.index('断点恢复预览（只读 · 不自动开跑）'), locked_text.index(PENDING_ENTRY))

    def test_overview_coexists_with_footprint_advice_and_single_pending_entry(self):
        """核对与 #415 足迹缺口建议及待核入口共存：两块同现、无断点、进度未知、有待核记录均无重复提示或丢失入口。"""
        from PySide6.QtWidgets import QVBoxLayout, QWidget
        from src.daily_flow.contracts import ActionPlan
        from src.daily_flow.failure import ResultView
        from src.overview import Overview, PENDING_ENTRY, PENDING_LINK, attach_pending_entry

        order = ('estate', 'mail', 'training', 'roam')
        digest = compute_config_digest(order)
        self.store.save(_interrupted_checkpoint(order, digest))

        gap_report = DailyReport.create()
        gap_report.modules = [
            ModuleResult('estate', ModuleStatus.COMPLETED, '城市地产', verified_actions=1, note='已核验'),
            ModuleResult('mail', ModuleStatus.PENDING, '邮件', note='未开始'),
            ModuleResult(
                'roam', ModuleStatus.PARTIAL, '城中漫游/足迹',
                note='还差 40 足迹，可见区域没有可领取的项目，已查到末尾；初始 20，足迹 60，距 100 档还差 40，礼盒已领 3/5',
            ),
        ]
        gap_report.finish('partial')

        box = QWidget()
        layout = QVBoxLayout(box)
        view = Overview()
        layout.addWidget(view)
        self.addCleanup(box.deleteLater)
        view.pending_journal = self.journal

        # 1. 两块同时出现（无待核记录）：恢复预览在前，足迹建议在后，无待核入口，无重复提示
        view.resume_store = self.store
        view.show_observation(gap_report.to_observation())
        self.app.processEvents()
        both_text = view.toPlainText()
        self.assertEqual(both_text.count('断点恢复预览（只读 · 不自动开跑）'), 1)
        self.assertEqual(both_text.count('足迹缺口建议（只读）'), 1)
        self.assertIn('当前足迹 60/100，还差 40 足迹', both_text)
        self.assertIn('消费项已拦截（缺预算/依据）：自动历练', both_text)
        self.assertIn('足迹自动补满', both_text)
        self.assertNotIn(PENDING_ENTRY, both_text)
        self.assertLess(both_text.index('断点恢复预览（只读 · 不自动开跑）'), both_text.index('足迹缺口建议（只读）'))

        # 2. 无断点：仅展示足迹缺口建议，不展示恢复预览
        view.resume_store = CheckpointStore(self.tmp / 'no-resume.json')
        view.show_observation(gap_report.to_observation())
        self.app.processEvents()
        no_cp_text = view.toPlainText()
        self.assertNotIn('断点恢复预览（只读 · 不自动开跑）', no_cp_text)
        self.assertIn('足迹缺口建议（只读）', no_cp_text)
        self.assertIn('当前足迹 60/100，还差 40 足迹', no_cp_text)

        # 3. 进度未知：未执行漫游且断点缺周期/账号/预算依据 -> 不推测进度、不自动续跑或消费
        unknown_report = DailyReport.create()
        unknown_report.modules = [
            ModuleResult('estate', ModuleStatus.COMPLETED, '城市地产', verified_actions=1, note='已核验'),
        ]
        unknown_report.finish('completed')
        unknown_cp_store = CheckpointStore(self.tmp / 'unknown-resume.json')
        unknown_cp = from_daily_report(
            gap_report, order, cycle_key='', account_digest='', config_digest=digest, stop_reason='manual_f10',
        )
        unknown_cp_store.save(unknown_cp)
        view.resume_store = unknown_cp_store
        view.show_observation(unknown_report.to_observation())
        self.app.processEvents()
        unk_text = view.toPlainText()
        self.assertIn('断点恢复预览（只读 · 不自动开跑）', unk_text)
        self.assertIn('足迹缺口建议（只读）', unk_text)
        self.assertIn('无法确认当前足迹，不推测进度', unk_text)
        self.assertIn('不会自动开跑', unk_text)
        self.assertNotIn(PENDING_ENTRY, unk_text)

        # 4. 有待核验记录：恢复预览 -> 锁定记录直达链接 -> 足迹待核停止提示 -> 唯一待核入口，且外层不重复加按钮
        self.journal.begin(ActionPlan('mail', 'mail_all', '邮件', '一键领取', '领取全部邮件', mutating=True))
        obs = gap_report.to_observation()
        rv = ResultView(
            '一键日常', obs.items, obs.source, obs.note,
            headline='一键日常已停止：存在待核验记录',
            detail='已有操作尚未核验。',
            record='daily-pending.json',
            locked_files=('daily-pending.json',),
            pending=True,
        )
        view.resume_store = self.store
        view.show_observation(rv)
        self.app.processEvents()
        pend_text = view.toPlainText()
        pend_html = view.toHtml()
        self.assertEqual(pend_text.count(PENDING_ENTRY), 1)
        self.assertIn('待核验阻断（不可重发）', pend_text)
        self.assertIn('存在待核验记录，无法确认当前足迹', pend_text)
        self.assertIn(f'{PENDING_LINK}#daily-pending.json', pend_html)
        self.assertLess(pend_html.index('断点恢复预览（只读 · 不自动开跑）'), pend_html.index(f'{PENDING_LINK}#daily-pending.json'))
        self.assertLess(pend_html.index(f'{PENDING_LINK}#daily-pending.json'), pend_html.index('足迹缺口建议（只读）'))
        self.assertLess(pend_html.index('足迹缺口建议（只读）'), pend_html.index(PENDING_ENTRY))
        self.assertIsNone(attach_pending_entry(layout, journal=self.journal))

    def test_show_resume_preview_reads_selected_extra_spending_changes(self):
        """真实桌面弹窗恢复预览：自动读取已选旅馆/咖啡真实 Config，改动旅馆倍率或咖啡领取次数即拦截旧授权。"""
        from ok import og
        from ok.ui.qt.kit import Dialog
        from ok.util.config import Config
        from src.tasks.ActivityTask import CoffeeTask
        from src.tasks.DailyUnifiedTask import DailyUnifiedTask
        from src.tasks.HotelTask import HotelTask

        self.enterContext(patch.object(Config, 'config_folder', str(self.tmp)))
        executor = MagicMock(paused=True, current_task=None, exclusive_owner=None, basic_options={})
        daily = DailyUnifiedTask(executor=executor, app=None)
        hotel = HotelTask(executor=executor, app=None)
        coffee = CoffeeTask(executor=executor, app=None)
        for t in (daily, hotel, coffee):
            t.load_config()
        daily.config['保存执行报告'] = False
        daily.config['希尔伯特旅馆'] = True
        daily.config['咖啡工坊'] = True
        hotel.config['自动领取宝箱奖励'] = False
        hotel.config['领奖倍率'] = '单倍领取'
        coffee.config['领取次数'] = 0
        executor.onetime_tasks = [daily, hotel, coffee]

        order, digest = plan_order_and_digest(daily.config, daily=daily)
        rep = DailyReport.create()
        rep.modules = [ModuleResult('estate', ModuleStatus.COMPLETED, '城市地产', verified_actions=1)]
        rep.finish('partial')
        cp = from_daily_report(
            rep, order, cycle_key='2026-12-26', account_digest='acct_ui',
            config_digest=digest, stop_reason='manual_f10',
        )
        cp_store = CheckpointStore(rdialog.checkpoint_path_for(daily))
        cp_store.save(cp)

        # 修改已选旅馆倍率与咖啡领取次数 -> 打开弹窗预览须识别为 config_changed，且不自动开跑
        hotel.config['领奖倍率'] = '双倍领取'
        coffee.config['领取次数'] = 2

        from PySide6.QtWidgets import QWidget
        parent_win = QWidget()
        parent_win.resize(1000, 900)
        self.addCleanup(parent_win.deleteLater)
        desk = MagicMock(task=daily)
        desk.window.return_value = parent_win
        seen = []

        def fake_exec(dlg):
            seen.append(dlg.model)
            return False

        verified_budget = BudgetSnapshot(enabled=True, confirmed=True, energy_remaining=120, idle_trip_remaining=60, source='shared_budget_374')
        with patch.object(og, 'app', SimpleNamespace(tr=lambda s: s), create=True), \
                patch('src.daily_preset_dialog.busy', return_value=False), \
                patch.object(Dialog, 'exec', fake_exec):
            model = rdialog.show_resume_preview(
                desk,
                store=cp_store,
                journal=rdialog.journal_for(cp_store.path),
                current_cycle_key='2026-12-26',
                current_account_digest='acct_ui',
                current_budget=verified_budget,
            )
        self.assertEqual(len(seen), 1)
        self.assertIs(model, seen[0])
        self.assertTrue(model.has_checkpoint)
        self.assertFalse(model.can_resume)
        self.assertFalse(model.can_execute_spending)
        self.assertEqual(model.reason_code, 'config_changed')
        executor.start.assert_not_called()


if __name__ == '__main__':
    unittest.main()
